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

namespace rocketride::store {
//-------------------------------------------------------------------------
/// @details
///		Define the things we are using
//-------------------------------------------------------------------------
using WordVector = std::vector<StackText>;
using MemberMethods = std::vector<IServiceFilterInstance *>;

class Binder {
private:
    //-----------------------------------------------------------------
    ///	@details
    ///		Define a mapping from a method name to its dispatch table
    //-----------------------------------------------------------------
    typedef struct MethodMap {
        const char *methodName;
        std::unique_ptr<MemberMethods> &dispatch;
    } MethodMap;

    //-----------------------------------------------------------------
    ///	@details
    ///		Ptr to our parent instance
    //-----------------------------------------------------------------
    IServiceFilterInstance *m_pInstance = nullptr;

    //-----------------------------------------------------------------
    ///	@details
    ///		Contains the bound methods for this instance
    //-----------------------------------------------------------------
    std::unordered_map<std::string, std::unique_ptr<std::vector<IServiceFilterInstance *>>> methodMap;

public:
    static constexpr std::array<const char *, 16> MethodNames = {"open",
                                                                 "tags",
                                                                 "text",
                                                                 "table",
                                                                 "words",
                                                                 "json",
                                                                 "audio",
                                                                 "video",
                                                                 "questions",
                                                                 "answers",
                                                                 "image",
                                                                 "classifications",
                                                                 "classificationContext",
                                                                 "documents",
                                                                 "closing",
                                                                 "close"};

    //-----------------------------------------------------------------
    ///	@details
    ///		Bind to our parent container instance
    //-----------------------------------------------------------------
    // Exported for node modules: IServiceFilterInstance's constructor is inline
    // and builds its binder, so a node's filter reaches this
    ROCKETRIDE_CORE_API Binder(IServiceFilterInstance *pThis);

    //-----------------------------------------------------------------
    ///	@details
    ///		Bind an instance to another on the given lane
    //-----------------------------------------------------------------
    virtual Error bind(const std::string &methodName, IServiceFilterInstance *pInstance) noexcept;
    virtual bool isPipeline() noexcept;
    virtual std::vector<std::string> getListeners() noexcept;
    virtual bool hasListener(const std::string &methodName) noexcept;

    static Error callMethods(Binder *pThis, const std::string &methodName,
                             std::function<Error(IServiceFilterInstance *)> fcn,
                             std::function<void(PIPELINE_TRACE_LEVEL, json::Value &)> serializeTrace) noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Methods that we support
    //-----------------------------------------------------------------
    virtual Error open(Entry &entry) noexcept;
    virtual Error writeTag(const TAG *pTag) noexcept;
    virtual Error writeText(const Utf16View &text) noexcept;
    virtual Error writeTable(const Utf16View &text) noexcept;
    virtual Error writeWords(const WordVector &textWords) noexcept;
    virtual Error writeJson(const json::Value &jsonData) noexcept;
    virtual Error writeAudio(const AVI_ACTION action, Text &mimeType, const pybind11::bytes &streamData) noexcept;
    virtual Error writeVideo(const AVI_ACTION action, Text &mimeType, const pybind11::bytes &streamData) noexcept;
    virtual Error writeImage(const AVI_ACTION action, Text &mimeType, const pybind11::bytes &streamData) noexcept;
    virtual Error writeQuestions(const pybind11::object &question) noexcept;
    virtual Error writeAnswers(const pybind11::object &answers) noexcept;
    virtual Error writeClassifications(const json::Value &classifications, const json::Value &classificationPolicy,
                                       const json::Value &classificationRules) noexcept;
    virtual Error writeClassificationContext(const json::Value &classifications) noexcept;
    virtual Error writeDocuments(const pybind11::object &documents) noexcept;
    virtual Error closing() noexcept;
    virtual Error close() noexcept;
};

//-------------------------------------------------------------------------
/// @details
///		Marks the calling thread as inside one pipe's chain while it lives
///		: a lane the binder runs on the pipe (callMethods), or a call
///		a node's handle makes into it (BoundCall). The marks of one thread
///		nest, innermost first. A put of a pipe from a thread inside its
///		chain comes from code the pipe is serving: it would end the binding
///		and free the slot with the write that called that code still in the
///		chain, and the next getPipe() could hand the slot to another caller,
///		so Python's putPipe refuses it.
///
///		A driver's mark (Kind::Driver: callMethods, the source-mode entries
///		of a Python node, cb_control) also counts the thread in on the
///		pipe's `driving` while it lives, when it is the thread's outermost
///		mark of that pipe: a driver on another thread (a C++ driver,
///		or a holder writing through a raw instance) is not counted in flight,
///		so putPipe() would not wait for it, and Python's putPipe refuses
///		while any thread drives the pipe. A call through a node's handle
///		(Kind::Call, BoundCall) is not counted there, nor is a driver's mark
///		nested in it: that call is counted in flight, and putPipe() waits
///		for it, so a holder's own put is never refused because
///		a node's worker is mid-call
//-------------------------------------------------------------------------
class InChain {
public:
    enum class Kind {
        // A call through a node's handle, counted in flight (BoundCall)
        Call,
        // A lane, source-mode entry or control the engine drives
        Driver
    };

    InChain(const ServicePipe &pipe, Kind kind) noexcept;
    ~InChain() noexcept;
    InChain(const InChain &) = delete;
    InChain &operator=(const InChain &) = delete;

    //-----------------------------------------------------------------
    /// @details
    ///		Whether the calling thread is inside the chain of the pipe
    ///		(its head, the pipe filter)
    //-----------------------------------------------------------------
    static bool isInside(const IServiceFilterInstancePipe *pipe) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		The innermost pipe whose chain the calling thread is inside,
    ///		or none. A thread inside a chain is running NODE CODE of that
    ///		pipe's binding: the engine's own openers are never inside one
    //-----------------------------------------------------------------
    static const IServiceFilterInstancePipe *innermost() noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		The refusal of a driver that came in after a put claimed its
    ///		binding. Python's putPipe claims the binding first and only
    ///		then looks at the pipe's `driving` count, and a driver counts
    ///		itself in first and only then looks here, so of a put and a
    ///		driver racing, at least one sees the other: the put refuses
    ///		(the driver is in the chain), or the driver does (the put
    ///		owns the binding). Only the mark that counted the thread in
    ///		looks: one nested in it was admitted with it. The thread
    ///		ending the binding is never refused (EndingScope::endingHere):
    ///		a node's endInstance writes on into the next node.
    ///
    ///		It judges the binding the driver entered, the generation read
    ///		at its count-in: a put that claimed that binding refuses it,
    ///		and so does a slot that already serves another binding by the
    ///		time it looks (the put it missed has freed the slot, and a get
    ///		has stamped it again), so it never runs node code in a binding
    ///		it did not enter.
    ///
    ///		The pair (the driver's count-in, then its read of
    ///		putGeneration; the put's claim, then its read of driving) MUST
    ///		stay sequentially consistent, the atomics' default order. Any
    ///		weaker order (acquire/release, relaxed) lets both sides miss
    ///		each other, and the put frees the slot under the driver
    ///	@returns
    ///		Error, when the driver must not run; none otherwise
    //-----------------------------------------------------------------
    Error refused() const noexcept;

private:
    const IServiceFilterInstancePipe *m_pipe;
    InChain *m_outer;
    // The pipe whose `driving` this mark counted in, none if it counted
    // nothing; held, so the count-out never reaches a pipe freed meanwhile
    ServicePipe m_driving;
    // The binding generation that pipe held when this mark counted in (0 for
    // none): refused() judges the binding the driver entered
    uint64_t m_generation = 0;
    uint64_t m_seq = 0;

    friend const IServiceFilterInstancePipe *innermostPipeScope() noexcept;
};

//-------------------------------------------------------------------------
/// @details
///		The binding the calling thread is ending: putPipe() for as long as
///		it runs, the endpoint's teardown running the end of a node still
///		bound, or a deferred end (endUnended). While a scope lives, a call
///		this thread makes through a handle of that binding is the end's
///		own (a node's endInstance using its own handle) and is admitted,
///		whatever the teardown has already marked on the pipe (closing, or
///		no longer busy). Scopes of one thread nest, innermost first
//-------------------------------------------------------------------------
class EndingScope {
public:
    EndingScope(const IServiceFilterInstancePipe *pipe, uint64_t generation) noexcept;
    ~EndingScope() noexcept;
    EndingScope(const EndingScope &) = delete;
    EndingScope &operator=(const EndingScope &) = delete;

    //-----------------------------------------------------------------
    /// @details
    ///		Whether the calling thread is ending the pipe's binding of
    ///		that generation: inside a scope of it. Never read from the
    ///		pipe's own ending marks, which outlive the put that set them
    //-----------------------------------------------------------------
    static bool endingHere(const IServiceFilterInstancePipe *pipe, uint64_t generation) noexcept;

private:
    const IServiceFilterInstancePipe *m_pipe;
    uint64_t m_generation;
    EndingScope *m_outer;
    uint64_t m_seq = 0;

    friend const IServiceFilterInstancePipe *innermostPipeScope() noexcept;
};

/// The pipe of whichever scope (`InChain` or `EndingScope`) was entered most
/// recently on the calling thread, or nullptr when outside both.
const IServiceFilterInstancePipe *innermostPipeScope() noexcept;
}  // namespace rocketride::store
