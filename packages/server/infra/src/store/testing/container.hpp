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
//	The container filter driver is installed within the store
//	stack and keeps track of all the data flowing through it. This
//	allows us to perform an operation and then check what happened
//
//-----------------------------------------------------------------------------
#pragma once

namespace rocketride::test {

//------------------------------------------------------------------------
/// @details
///		Define the flags for objects - these flags are also
///		passed directly into the java tika engine. See
///		TikaApi.java if these are changed!
///
///		These are declared here since they are shared amongst
///		the Selection class, then Entry class and tika
//-------------------------------------------------------------------------
class FILTER_TEST_FLAGS {
public:
    static constexpr uint32_t NONE = 0;
    static constexpr uint32_t SKIP_METADATA = BIT(0);
    static constexpr uint32_t SKIP_BEGINSTREAM = BIT(1);
};

//-------------------------------------------------------------------------
/// @details
///		Define a simple container that will create an endpoint and manage
///		the test process
//-------------------------------------------------------------------------
class ROCKETRIDE_CORE_API IFilterTest {
public:
    static const uint32_t DefaultFlags =
        Entry::FLAGS::SIGNING | Entry::FLAGS::INDEX | Entry::FLAGS::CLASSIFY;
    static const uint32_t DefaultFilterFlags = FILTER_TEST_FLAGS::NONE;

    //-----------------------------------------------------------------
    //  Constructors/destructor
    //-----------------------------------------------------------------
    // Defined in container.cpp: it releases engine memory, which only the
    // module can reach
    virtual ~IFilterTest() noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Create a test filter with the specified layers
    ///	@param[in]	filters
    ///		Filters to instantiate
    //-----------------------------------------------------------------
    IFilterTest(
        TextVector filters,
        json::Value testConfig = json::Value(json::ValueType::nullValue),
        uint32_t filterFlags = DefaultFilterFlags)
        : m_config(testConfig),
          m_filters(filters),
          m_filterFlags(filterFlags) {}

    //-----------------------------------------------------------------
    // Public API - low-level API
    //-----------------------------------------------------------------
    Error connect(
        store::OPEN_MODE openMode = store::OPEN_MODE::TARGET) noexcept;
    ErrorOr<store::ServicePipe> getPipe() noexcept;
    ErrorOr<store::ServicePipe> openObjectSimple(
        TextView name, uint32_t flags = DefaultFlags) noexcept;
    ErrorOr<store::ServicePipe> openObject(
        TextView name, uint32_t flags = DefaultFlags) noexcept;
    Entry getDummyEntry(TextView name);
    Error writeTagBeginObject(store::ServicePipe pipe, Entry &entry) noexcept;
    Error writeTagBeginStream(
        store::ServicePipe pipe,
        store::TAG_OBJECT_STREAM_BEGIN::STREAM_TYPE streamType =
            store::TAG_OBJECT_STREAM_BEGIN::STREAM_TYPE::STREAM_DATA,
        Dword streamAttributes = store::TAG_ATTRIBUTES::INSTANCE_DATA,
        Dword streamSize = 0, Qword streamOffset = 0,
        Text streamName = {}) noexcept;
    Error writeTagData(store::ServicePipe pipe, size_t size,
                       const void *pData) noexcept;
    Error writeTagEndStream(store::ServicePipe pipe) noexcept;
    Error writeTagEndObject(store::ServicePipe pipe) noexcept;
    Error closeObjectSimple(store::ServicePipe pipe) noexcept;
    Error closeObject(store::ServicePipe pipe) noexcept;
    Error putPipe(store::ServicePipe pipe) noexcept;
    Error disconnect() noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Ends the filters below the pipe head, bottom-up, as the
    ///		endpoint's end does, but keeps the head, the endpoint and the
    ///		tag buffer: a test can still send an open or tags through the
    ///		pipe into the ended filters. disconnect() ends them again
    ///	@param[in]	pipe
    ///		The pipe whose filters to end
    //-----------------------------------------------------------------
    Error endFilters(store::ServicePipe pipe) noexcept;

    const Entry &getEntry() const noexcept { return m_entry; }

    //-----------------------------------------------------------------
    // Public API - high-level API - sends text through writeTag
    //-----------------------------------------------------------------
    Error writeTagData(TextView file, size_t size, const void *pData,
                       uint32_t flags = DefaultFlags) noexcept;
    Error writeTagData(TextView file, TextView text,
                       uint32_t flags = DefaultFlags) noexcept;
    Error writeTagData(TextView file, std::initializer_list<TextView> text,
                       uint32_t flags = DefaultFlags) noexcept;
    Error writeTagData(TextView file, Utf16View text,
                       uint32_t flags = DefaultFlags) noexcept;
    Error writeTagData(TextView file, const char8_t *pText,
                       uint32_t flags) noexcept;
    Error writeTagData(TextView file, OutputData data,
                       uint32_t flags = DefaultFlags) noexcept;
    Error sendFile(TextView file, uint32_t flags = DefaultFlags) noexcept;

    //-----------------------------------------------------------------
    // Public API - high-level API - sends text through writeText
    //-----------------------------------------------------------------
    Error sendText(TextView file, Utf16View text,
                   uint32_t flags = DefaultFlags) noexcept;

private:
    //-----------------------------------------------------------------
    // Utility functions
    //-----------------------------------------------------------------
    virtual Error getTagBuffer(store::TAG **ppTag) noexcept;

private:
    //-----------------------------------------------------------------
    /// @details
    ///		Declare our factory info
    //-----------------------------------------------------------------
    store::ServiceEndpoint m_endpoint;

    //-----------------------------------------------------------------
    /// @details
    ///		Buffer we use to write data. Created by connect
    //-----------------------------------------------------------------
    Byte *m_pBuffer = nullptr;

    //-----------------------------------------------------------------
    /// @details
    ///		The entry we current are using
    //-----------------------------------------------------------------
    Entry m_entry;

    //-----------------------------------------------------------------
    /// @details
    ///		Filters passed in the contructor
    //-----------------------------------------------------------------
    TextVector m_filters;

    //-----------------------------------------------------------------
    /// @details
    ///		Configuration passed in the constructor
    //-----------------------------------------------------------------
    json::Value m_config;

    //-----------------------------------------------------------------
    /// @details
    ///		Buffer to construct processing result
    //-----------------------------------------------------------------
    std::vector<Byte> m_Buffer;

    //-----------------------------------------------------------------
    /// @details
    ///		Built in tag buffer allocated only when needed via the
    ///		allocateTagBuffer member
    //-----------------------------------------------------------------
    store::TAG *m_pTagBuffer = nullptr;

    //-----------------------------------------------------------------
    /// @details
    ///		Flags that influence what filters are active
    //-----------------------------------------------------------------
    uint32_t m_filterFlags = {};
};
}  // namespace rocketride::test
