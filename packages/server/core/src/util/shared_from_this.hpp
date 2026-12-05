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

namespace rocketride {

// This simple class makes the standard shared from this class a little
// easier to use
template <typename SharedType>
class SharedFromThis : public std::enable_shared_from_this<SharedType> {
public:
    using ElemType = SharedType;
    using WeakPtrType = std::weak_ptr<SharedType>;
    using PtrType = std::shared_ptr<SharedType>;
    using ConstPtrType = std::shared_ptr<const SharedType>;
    using ConstWeakPtrType = std::weak_ptr<const SharedType>;
    using ThisType = SharedFromThis<SharedType>;

    auto thisWPtr() noexcept {
        return std::enable_shared_from_this<SharedType>::weak_from_this();
    }

    auto thisWPtr() const noexcept {
        return std::enable_shared_from_this<SharedType>::weak_from_this();
    }

    auto thisPtr() noexcept { return thisWPtr().lock(); }

    auto thisPtr() const noexcept { return thisWPtr().lock(); }
};

}  // namespace rocketride
