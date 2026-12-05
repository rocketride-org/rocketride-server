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

namespace rocketride::file {

template <typename ChrT, typename AllocT, typename Out>
inline void __toData(const FilePath<ChrT, AllocT> &path,
                     Out &out) noexcept(false) {
    // If its invalid we don't want to pack it
    if (!path.valid())
        APERR_THROW(Ec::PackInvalid, "Attempt to pack invalid path", path);

    // Already have overloads for strings, forward to them directly
    __toData(path.gen(), out);
}

template <typename ChrT, typename AllocT, typename In>
inline void __fromData(FilePath<ChrT, AllocT> &path,
                       const In &in) noexcept(false) {
    // Already have overloads for strings, read it in as a Text
    Text gen;
    *_fda(in, gen);

    // Assign then verify its valid
    path = gen;
    if (!path.valid())
        APERR_THROW(Ec::PackInvalid, "Unpacked invalid path", gen);
}

}  // namespace rocketride::file
