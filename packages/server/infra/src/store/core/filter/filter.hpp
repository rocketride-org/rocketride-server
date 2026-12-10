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

//-----------------------------------------------------------------------------
//
//	Declares the interface for services and their pipes
//
//-----------------------------------------------------------------------------
#pragma once

namespace rocketride::store {
namespace python_base {
class FilterCallbacks;
}

//-------------------------------------------------------------------------
/// @details
///		Define the things we are using
//-------------------------------------------------------------------------
using WordVector = std::vector<StackText>;

//-------------------------------------------------------------------------
/// @details
///		This is the filter driver which all filters/targets/sources must
///		implement
//-------------------------------------------------------------------------
class ROCKETRIDE_CORE_API IServiceFilterInstance {
public:
    //-----------------------------------------------------------------
    // Delete copy constructor and copy assignment operator. If you
    // get compile errors, you need to figure out why you are copying
    //-----------------------------------------------------------------
    IServiceFilterInstance(const IServiceFilterInstance &) = delete;
    IServiceFilterInstance &operator=(const IServiceFilterInstance &) = delete;

    //-----------------------------------------------------------------
    // Delete move constructor and move assignment operator. If you
    // get compile errors, you need to figure out why you are moving
    //-----------------------------------------------------------------
    IServiceFilterInstance(IServiceFilterInstance &&) = delete;
    IServiceFilterInstance &operator=(IServiceFilterInstance &&) = delete;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Lvl::ServiceFilter;

    //-----------------------------------------------------------------
    /// @details
    ///		Declare our factory type
    //-----------------------------------------------------------------
    static constexpr auto FactoryType = "iFilterInstance";
    // Interfaces derived from this class share its factory registry, and every
    // method stored in it returns a pointer to this root
    using FactoryRoot = IServiceFilterInstance;

    template <typename Buffer>
    auto __toString(Buffer &buff) const noexcept {
        buff << m_openMode << " [" << pipeId << "]";
    }

    //-----------------------------------------------------------------
    /// @details
    ///		Factory args
    //-----------------------------------------------------------------
    struct FactoryArgs {
        IPipeType pipeType;
        ServiceEndpoint &endpoint;
        ServiceGlobal &global;
        ServicePipe &pipe;
    };

    //-----------------------------------------------------------------
    /// @details
    ///		Static factory hook to create the appropriate type
    //-----------------------------------------------------------------
    static ErrorOr<ServiceInstancePtr> __factory(Location location, uint32_t requiredFlags, FactoryArgs args) noexcept {
        return Factory::find<IServiceFilterInstance>(location, requiredFlags, args.pipeType.physicalType, args);
    }

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    virtual ~IServiceFilterInstance();
    IServiceFilterInstance(const FactoryArgs &args) noexcept
        : pipeType(args.pipeType), endpoint(args.endpoint), global(args.global), pipe(args.pipe), binder(this) {
        m_openMode = endpoint->config.openMode;
        LOGPIPE();
    };

    //-----------------------------------------------------------------
    // Public API - all modes
    //-----------------------------------------------------------------
    virtual Error beginFilterInstance() noexcept;
    virtual Error endFilterInstance() noexcept;
    virtual Error ioControl(IOCTRL *pCommand) noexcept { return pDown->ioControl(pCommand); }

    //-----------------------------------------------------------------
    // filter.source.cpp
    //
    // Source mode (only available when ENDPOINT_MODE::SOURCE)
    //		These functions are called by a source mode driver to send
    //		data to the target the eventual target. They will call
    //		down through the source chain, eventually end up in bottom
    //		which will forward them to the top of the target
    //-----------------------------------------------------------------
    virtual uint32_t getThreadCount(uint32_t currentThreadCount) const noexcept;
    virtual Error renderObject(ServicePipe &target, Entry &object) noexcept;
    virtual Error checkChanged(Entry &object) noexcept;
    virtual Error getPermissions(Entry &entry) noexcept;
    virtual ErrorOr<size_t> getPermissions(std::vector<Entry> &entries) noexcept;
    virtual Error prepareObject(Entry &entry) noexcept;
    virtual Error checkPermissions(Entry &object) noexcept;
    virtual ErrorOr<size_t> checkPermissions(std::vector<Entry> &entries) noexcept;
    virtual ErrorOr<bool> stat(Entry &entry) noexcept;
    virtual ErrorOr<std::list<Text>> outputPermissions() noexcept;

    virtual Error sendOpen(ServicePipe &target, Entry &entry) noexcept;
    virtual Error sendTag(ServicePipe &target, const TAG *pTag) noexcept;
    virtual Error sendTagMetadata(ServicePipe &target, json::Value &metadata) noexcept;
    virtual Error sendTagBeginObject(ServicePipe &target) noexcept;
    virtual Error sendTagBeginStream(ServicePipe &target) noexcept;
    virtual Error sendTagData(ServicePipe &target, size_t size, const void *pData) noexcept;
    virtual Error sendTagEndStream(ServicePipe &target) noexcept;
    virtual Error sendTagEndObject(ServicePipe &target, Error completionCode) noexcept;
    virtual Error sendText(ServicePipe &target, const TextBlock &text) noexcept;
    virtual Error sendTable(ServicePipe &target, const TextBlock &text) noexcept;
    virtual Error sendWords(ServicePipe &target, const WordVector &textWords) noexcept;
    virtual Error sendJson(ServicePipe &target, const json::Value &jsonData) noexcept;
    virtual Error sendAudio(ServicePipe &target, const AVI_ACTION action, Text &mimeType,
                            const Bytes &streamData) noexcept;
    virtual Error sendVideo(ServicePipe &target, const AVI_ACTION action, Text &mimeType,
                            const Bytes &streamData) noexcept;
    virtual Error sendImage(ServicePipe &target, const AVI_ACTION action, Text &mimeType,
                            const Bytes &streamData) noexcept;
    virtual Error sendQuestions(ServicePipe &target, const Payload &question) noexcept;
    virtual Error sendAnswers(ServicePipe &target, const Payload &answers) noexcept;
    virtual Error sendClassifications(ServicePipe &target, const json::Value &classifications, const json::Value &,
                                      const json::Value &) noexcept;
    virtual Error sendClassificationContext(ServicePipe &target, const json::Value &classifications) noexcept;
    virtual Error sendDocuments(ServicePipe &target, const Payload &documents) noexcept;
    virtual Error sendClose(ServicePipe &target) noexcept;

    //-----------------------------------------------------------------
    // filter.target.cpp
    //
    // Target mode (only available when ENDPOINT_MODE::TARGET)
    //		These functions code be overriden by a filter driver
    //		to intercept data as it flows through the pipe. In addition,
    //		if you call these within the target, the call will be
    //		pass on to the next driver below. They can only be used
    //		when the endpoint is in TARGET mode
    //-----------------------------------------------------------------
    virtual Error control(const Payload &control) noexcept { return {}; };
    virtual Error open(Entry &entry) noexcept;
    virtual Error writeTag(const TAG *pTag) noexcept { return binder.writeTag(pTag); }
    virtual Error writeText(const TextBlock &text) noexcept { return binder.writeText(text); }
    virtual Error writeTable(const TextBlock &text) noexcept { return binder.writeTable(text); };
    virtual Error writeWords(const WordVector &textWords) noexcept { return binder.writeWords(textWords); }
    virtual Error writeJson(const json::Value &jsonData) noexcept { return binder.writeJson(jsonData); }
    virtual Error writeAudio(const AVI_ACTION action, Text &mimeType, const Bytes &streamData) noexcept {
        return binder.writeAudio(action, mimeType, streamData);
    };
    virtual Error writeVideo(const AVI_ACTION action, Text &mimeType, const Bytes &streamData) noexcept {
        return binder.writeVideo(action, mimeType, streamData);
    };
    virtual Error writeImage(const AVI_ACTION action, Text &mimeType, const Bytes &streamData) noexcept {
        return binder.writeImage(action, mimeType, streamData);
    };
    virtual Error writeQuestions(const Payload &question) noexcept { return binder.writeQuestions(question); };
    virtual Error writeAnswers(const Payload &answers) noexcept { return binder.writeAnswers(answers); };
    virtual Error writeClassifications(const json::Value &classifications, const json::Value &classificationPolicy,
                                       const json::Value &classificationRules) noexcept {
        return binder.writeClassifications(classifications, classificationPolicy, classificationRules);
    }
    virtual Error writeClassificationContext(const json::Value &classifications) noexcept {
        return binder.writeClassificationContext(classifications);
    }
    virtual Error writeDocuments(const Payload &documents) noexcept { return binder.writeDocuments(documents); }
    virtual Error closing() noexcept { return binder.closing(); }
    virtual Error close() noexcept;
    virtual Error removeObject(Entry &entry) { return pDown->removeObject(entry); }

    //-----------------------------------------------------------------
    // filter.util.cpp
    //
    // Utility functions
    //-----------------------------------------------------------------
    virtual Error bindLinkages(size_t pipeId, size_t filterLevel, ServiceInstance filterDown) noexcept final;
    virtual Error getTagBuffer(TAG **ppTag) noexcept;
    virtual Error getIOBuffer(IOBuffer **ppIOBuffer) noexcept;
    virtual bool isPrimaryDataStream(TAG_OBJECT_STREAM_BEGIN *pTag) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Methods for Python nodes, defined by the Python host
    //-----------------------------------------------------------------
    friend python_base::FilterCallbacks;

    //-----------------------------------------------------------------
    /// @details
    ///		Keeps track of all of our binding connections
    //-----------------------------------------------------------------
    Binder binder;

    //-----------------------------------------------------------------
    /// @details
    ///		Keeps track of all of our control/invoke interfaces
    //-----------------------------------------------------------------
    std::map<std::string, std::vector<int>, std::less<>> controller;

    //-----------------------------------------------------------------
    /// @details
    ///		Our endpoint
    //-----------------------------------------------------------------
    ServiceEndpoint endpoint;

    //-----------------------------------------------------------------
    /// @details
    ///		Our global data
    //-----------------------------------------------------------------
    ServiceGlobal global;

    //-----------------------------------------------------------------
    /// @details
    ///		Weak ptr to this
    //-----------------------------------------------------------------
    ServiceInstanceWeak instance;

    //-----------------------------------------------------------------
    /// @details
    ///		This is a ptr to the top pipe::IFilter. We need it to
    ///     store instance pipe specific event handlers
    //-----------------------------------------------------------------
    ServicePipe pipe;

    //-----------------------------------------------------------------
    /// @details
    ///		This is still valid
    //-----------------------------------------------------------------
    ServiceInstance pDown;

    //-----------------------------------------------------------------
    /// @details
    ///		The logical type of filter
    //-----------------------------------------------------------------
    IPipeType pipeType;

    //-----------------------------------------------------------------
    /// @details
    ///		The currently opened enty
    //-----------------------------------------------------------------
    Entry *currentEntry = nullptr;

    //-----------------------------------------------------------------
    /// @details
    ///		Per-object stream_index counters for the stream descriptor
    ///		(stream_descriptor.hpp); reset in open(). Plain (non-atomic) is
    ///		safe: an instance is owned by one thread for its open->close
    ///		lifecycle (pooled via `busy`).
    //-----------------------------------------------------------------
    uint32_t videoStreamIndex = 0;
    uint32_t audioStreamIndex = 0;
    uint32_t imageStreamIndex = 0;

    //-----------------------------------------------------------------
    /// @details
    ///		Keeps an entry opened by a Python node alive
    //-----------------------------------------------------------------
    std::shared_ptr<Entry> currentEntryOwner;

    //-----------------------------------------------------------------
    /// @details
    ///		Pipe id - used for debugging
    //-----------------------------------------------------------------
    size_t pipeId = 0;

    //-----------------------------------------------------------------
    /// @details
    ///		Filter level - used for debugging
    //-----------------------------------------------------------------
    size_t filterLevel = 0;

    //-----------------------------------------------------------------
    /// Indicates whether this pipe is available or not
    //-----------------------------------------------------------------
    bool busy = false;

    //-------------------------------------------------------------
    /// @details
    ///		Debugger support
    //-------------------------------------------------------------
    Debugger debugger;

protected:
    //-----------------------------------------------------------------
    /// @details
    ///		Built in tag buffer allocated only when needed via the
    ///		allocateTagBuffer member
    //-----------------------------------------------------------------
    TAG *m_pTagBuffer = nullptr;

    //-----------------------------------------------------------------
    /// @details
    ///		Built in IO buffer allocated only when needed via the
    ///		allocateTagBuffer member
    //-----------------------------------------------------------------
    IOBuffer *m_pIOBuffer = nullptr;

    //-----------------------------------------------------------------
    /// @details
    ///		Contains the modified target path based on the
    ///		source path (generated by mapPath)
    //-----------------------------------------------------------------
    Url m_targetObjectUrl;

    //=================================================================
    // The following have been moved from the python instance class
    // to here so we can use them in both ILoader and
    // IPythonFilterBase
    //=================================================================

    //-----------------------------------------------------------------
    /// @details
    ///		Ptr to the target - set during renderObject
    //-----------------------------------------------------------------
    ServicePipe *m_pTarget = nullptr;

    //-----------------------------------------------------------------
    /// @details
    ///		Flag indicating if we have sent metadata yet
    //-----------------------------------------------------------------
    bool m_metadataWritten = false;

    //-----------------------------------------------------------------
    /// @details
    ///		The collected metadata
    //-----------------------------------------------------------------
    json::Value m_metadata;

    //-------------------------------------------------------------
    /// @details
    ///		Information about users.
    //-------------------------------------------------------------
    std::unordered_map<Text, perms::UserRecord> m_users;
    mutable async::SharedLock m_lockUsers;

    //-------------------------------------------------------------
    /// @details
    ///		Information about groups.
    //-------------------------------------------------------------
    std::unordered_map<Text, perms::GroupRecord> m_groups;
    mutable async::SharedLock m_lockGroups;

protected:
    void preprocessPermissions(Entry &object) noexcept;

    //-------------------------------------------------------------
    /// @details
    ///		Store the open mode during construction. This allows
    ///		us to log the destruction
    //-------------------------------------------------------------
    OPEN_MODE m_openMode;
};

//-------------------------------------------------------------------------
/// @details
///		This is the common class definition for a filter driver. A filter
///		contains two classes, the first, this one, contains the global
///		data shared among all instances of a filter
//-------------------------------------------------------------------------
class ROCKETRIDE_CORE_API IServiceFilterGlobal {
public:
    using Path = file::Path;

    //-----------------------------------------------------------------
    // Delete copy constructor and copy assignment operator. If you
    // get compile errors, you need to figure out why you are copying
    //-----------------------------------------------------------------
    IServiceFilterGlobal(const IServiceFilterGlobal &) = delete;
    IServiceFilterGlobal &operator=(const IServiceFilterGlobal &) = delete;

    //-----------------------------------------------------------------
    // Delete move constructor and move assignment operator. If you
    // get compile errors, you need to figure out why you are moving
    //-----------------------------------------------------------------
    IServiceFilterGlobal(IServiceFilterGlobal &&) = delete;
    IServiceFilterGlobal &operator=(IServiceFilterGlobal &&) = delete;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Lvl::ServiceFilter;

    //-----------------------------------------------------------------
    /// @details
    ///		Declare our factory type
    //-----------------------------------------------------------------
    static constexpr auto FactoryType = "iFilterGlobal";
    // Interfaces derived from this class share its factory registry, and every
    // method stored in it returns a pointer to this root
    using FactoryRoot = IServiceFilterGlobal;

    template <typename Buffer>
    auto __toString(Buffer &buff) const noexcept {
        buff << m_openMode << " "
             << "[G]";
    }

    //-----------------------------------------------------------------
    /// @details
    ///		Factory args
    //-----------------------------------------------------------------
    struct FactoryArgs {
        IPipeType pipeType;
        ServiceEndpoint &endpoint;
    };

    //-----------------------------------------------------------------
    /// @details
    ///		Static factory hook to create the appropriate type
    //-----------------------------------------------------------------
    static ErrorOr<ServiceGlobalPtr> __factory(Location location, uint32_t requiredFlags, FactoryArgs args) noexcept {
        // Instantiate it
        return Factory::find<IServiceFilterGlobal>(location, requiredFlags, args.pipeType.physicalType, args);
    }

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    virtual ~IServiceFilterGlobal();
    IServiceFilterGlobal(const FactoryArgs &args) noexcept : pipeType(args.pipeType), endpoint(args.endpoint) {
        m_openMode = endpoint->config.openMode;
        LOGPIPE();
    };

    //-----------------------------------------------------------------
    // Public API
    //-----------------------------------------------------------------
    virtual Error beginFilterGlobal() noexcept;
    virtual Error endFilterGlobal() noexcept;

    virtual Error validateConfig() noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Our endpoint
    //-----------------------------------------------------------------
    ServiceEndpoint endpoint;

    //-----------------------------------------------------------------
    /// @details
    ///		Weak ptr to this
    //-----------------------------------------------------------------
    ServiceGlobalWeak global;

    //-----------------------------------------------------------------
    /// @details
    ///		The logical/phyiscal type of this filter
    //-----------------------------------------------------------------
    IPipeType pipeType;

protected:
    //-------------------------------------------------------------
    /// @details
    ///		Store the open mode during construction. This allows
    ///		us to log the destruction
    //-------------------------------------------------------------
    OPEN_MODE m_openMode;
};
}  // namespace rocketride::store
