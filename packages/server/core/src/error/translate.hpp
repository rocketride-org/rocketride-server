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

namespace rocketride::error {
// Translates an exception into a re-thrown Error exception
template <typename Call, typename... Args>
inline typename std::invoke_result_t<Call, Args...> translate(
    Location location, Call &&call, Args &&...args) noexcept(false) {
    try {
        if constexpr (std::is_void_v<
                          typename std::invoke_result_t<Call, Args...>>) {
            std::invoke(std::forward<Call>(call), std::forward<Args>(args)...);
            return;
        } else
            return std::invoke(std::forward<Call>(call),
                               std::forward<Args>(args)...);
    } catch (const Error &e) {
        throw e;
    } catch (const std::exception &e) {
        throw APERR(Ec::Exception, e);
    }
}

#define _translate(...) ::rocketride::error::translate(_location, __VA_ARGS__)

}  // namespace rocketride::error
