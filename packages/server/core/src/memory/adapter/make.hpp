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

namespace rocketride::memory::adapter {

template <typename T>
inline auto makeInput(T &&in, std::optional<file::Path> path = {}) noexcept {
    if constexpr (concepts::IsInputV<T>) {
        if (!path || in.path() == path.value()) return in;
        if constexpr (traits::IsDetectedExact<
                          T, concepts::DetectConstMakeMethod, T>{})
            return in.make(*std::exchange(path, std::nullopt));
        else
            return makeInput(*in, std::move(path));
    } else
        return Input<traits::StripT<T>>(std::forward<T>(in), std::move(path));
}

template <typename T>
inline auto makeOutput(T &&out, std::optional<file::Path> path = {}) noexcept {
    if constexpr (concepts::IsOutputV<T>) {
        if (!path || out.path() == path.value()) return out;
        if constexpr (traits::IsDetectedExact<T, concepts::DetectMakeMethod,
                                              T>{})
            return out.make(*std::exchange(path, std::nullopt));
        else
            return makeOutput(*out, std::move(path));
    } else
        return Output<traits::StripT<T>>{std::forward<T>(out), std::move(path)};
}

}  // namespace rocketride::memory::adapter
