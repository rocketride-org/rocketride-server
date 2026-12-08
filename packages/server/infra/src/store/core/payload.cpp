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

#include <infra.h>

namespace rocketride::store {
namespace {
class OwnedBytes : public IPayload {
public:
    explicit OwnedBytes(std::string data) noexcept : data(std::move(data)) {}

    const std::string data;
};
}  // namespace

IPayload::~IPayload() noexcept = default;

size_t IPayload::count() const noexcept { return 0; }

json::Value IPayload::toJson() const noexcept { return {}; }

Bytes::Bytes(const void *data, size_t size, Payload owner) noexcept
    : m_data(static_cast<const char *>(data), size), m_owner(std::move(owner)) {}

Bytes::Bytes(std::string data) {
    auto owned = std::make_shared<const OwnedBytes>(std::move(data));
    m_data = owned->data;
    m_owner = std::move(owned);
}
}  // namespace rocketride::store
