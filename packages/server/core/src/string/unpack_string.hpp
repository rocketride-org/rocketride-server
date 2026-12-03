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

namespace rocketride::string::detail {

template <typename T, typename B>
inline Error unpack(T &arg, const FormatOptions &opts, const B &buff,
                    PackTag::String) noexcept {
    static_assert(
        std::is_assignable_v<T, Utf8> || std::is_assignable_v<T, Utf16>,
        "Invalid argument for unpack");

    if constexpr (traits::IsSameTypeV<typename B::ElemType, Utf16Chr>) {
        if constexpr (std::is_assignable_v<T, Utf16>) {
            if (!buff.empty()) arg = buff.toString();
        } else if constexpr (std::is_assignable_v<T, Utf8>) {
            if (!buff.empty()) arg = _tr<Utf8>(buff.toString());
        } else {
            static_assert(sizeof(T) == 0, "Unexpected branch");
        }
    } else if constexpr (traits::IsSameTypeV<typename B::ElemType, Utf8Chr>) {
        if constexpr (std::is_assignable_v<T, Utf8>) {
            if (!buff.empty()) arg = buff.toString();
        } else if constexpr (std::is_assignable_v<T, Utf16>) {
            if (!buff.empty()) arg = _tr<Utf16>(buff.toView());
        } else {
            static_assert(sizeof(T) == 0, "Unexpected branch");
        }
    } else {
        static_assert(sizeof(T) == 0, "Unsupported buffer encoding");
    }

    return {};
}

}  // namespace rocketride::string::detail
