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

namespace rocketride::memory {

template <typename DataT, typename ChrT, typename AllocT, typename TraitsT,
          typename = std::enable_if<sizeof(DataT) == sizeof(ChrT)>>
inline bool operator==(const Data<DataT, AllocT> &data,
                       string::StrView<ChrT, TraitsT> str) noexcept {
    return string::StrView<ChrT, TraitsT>{data.template cast<const ChrT>(),
                                          data.size()} == str;
}

template <typename DataT, typename ChrT, typename TraitsT,
          typename = std::enable_if<sizeof(DataT) == sizeof(ChrT)>>
inline bool operator==(DataView<DataT> data,
                       string::StrView<ChrT, TraitsT> str) noexcept {
    return string::StrView<ChrT, TraitsT>{data.template cast<const ChrT>(),
                                          data.size()} == str;
}

}  // namespace rocketride::memory