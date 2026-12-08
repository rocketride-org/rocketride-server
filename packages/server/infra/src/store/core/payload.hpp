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
// An object the engine passes between filters without looking inside
class ROCKETRIDE_CORE_API IPayload {
public:
    virtual ~IPayload() noexcept;

    // For pipeline traces: item count of a collection, 0 otherwise
    virtual size_t count() const noexcept;

    // For pipeline traces: a JSON view, null if none
    virtual json::Value toJson() const noexcept;
};

using Payload = std::shared_ptr<const IPayload>;

// Read-only audio/video/image bytes: owned, kept alive by an owner, or borrowed for the call
class ROCKETRIDE_CORE_API Bytes {
public:
    Bytes() noexcept = default;
    Bytes(const void *data, size_t size, Payload owner = {}) noexcept;
    explicit Bytes(std::string data);

    const char *data() const noexcept { return m_data.data(); }
    size_t size() const noexcept { return m_data.size(); }
    bool empty() const noexcept { return m_data.empty(); }
    std::string_view view() const noexcept { return m_data; }

    // Empty for borrowed bytes
    const Payload &owner() const noexcept { return m_owner; }

private:
    std::string_view m_data;
    Payload m_owner;
};
}  // namespace rocketride::store
