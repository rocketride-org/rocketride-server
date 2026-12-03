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

// Generic low level ptr based string apis with string view which perfectly
// emulate their c counterparts they replace with stronger type saftey
// and bounds checking with templated character type handling
#pragma once

namespace rocketride::string {

// Determine the length of a string view
template <typename ChrT, typename TraitT>
inline decltype(auto) Strlen(StrView<ChrT, TraitT> str) noexcept {
    return str.size();
}

// Compares two string views lexographically
template <typename ChrT, typename TraitT>
inline decltype(auto) Strcmp(StrView<ChrT, TraitT> str1,
                             StrView<ChrT, TraitT> str2) noexcept {
    return str1.compare(str2);
}

// Compares two string views lexographically, without case for ascii
// characters (trait dependant)
template <typename ChrT, typename TraitT>
inline decltype(auto) Stricmp(StrView<ChrT, TraitT> str1,
                              StrView<ChrT, TraitT> str2) noexcept {
    return NoCase<ChrT>::compare(str1.data(), str2.data(),
                                 std::min(str1.size() + 1, str2.size() + 1));
}

// Compares two string views lexographically, with a hard limit on the
// character count to include in the comparison
template <typename ChrT, typename TraitT>
inline decltype(auto) Strncmp(StrView<ChrT, TraitT> str1,
                              StrView<ChrT, TraitT> str2, size_t cnt) noexcept {
    return TraitT::compare(str1.data(), str2.data(),
                           std::min(std::min(str1.size(), str2.size()), cnt));
}

// Check whether two strings views are equal
template <typename ChrT, typename TraitT>
inline decltype(auto) Streql(StrView<ChrT, TraitT> str1,
                             StrView<ChrT, TraitT> str2) noexcept {
    return Strcmp<ChrT, TraitT>(str1, str2) == 0;
}

// Check whether two strings views are equal, without considering case
// (ascii usually, trait dependent however)
template <typename ChrT, typename TraitT>
inline decltype(auto) Strieql(StrView<ChrT, TraitT> str1,
                              StrView<ChrT, TraitT> str2) noexcept {
    return Stricmp<ChrT, TraitT>(str1, str2) == 0;
}

// Locate a character within the string view
template <typename ChrT, typename TraitT>
inline const ChrT *Strchr(StrView<ChrT, TraitT> str1, ChrT chr) noexcept {
    if (auto pos = str1.find(chr); pos != StrView<ChrT, TraitT>::npos)
        return &str1.at(pos);
    return nullptr;
}

// Concatinate a strview to a destination character type of same width.
// The dest string must be null terminated, otherwise this will crash.
template <typename ChrT, typename TraitT, typename DestChrT>
inline auto Strcat(DestChrT *dest, StrView<ChrT, TraitT> source) noexcept {
    static_assert(sizeof(DestChrT) == sizeof(ChrT),
                  "Incorrect size type for copy target");
    auto destCast = reinterpret_cast<ChrT *>(dest);

    auto ptr =
        TraitT::find(destCast, std::numeric_limits<size_t>::max(), ChrT(0));
    return TraitT::copy(const_cast<ChrT *>(ptr), source.data(), source.size());
}

// Copy a string views contents into a destination character ptr
template <typename ChrT, typename TraitT, typename DestChrT>
inline auto Strcpy(DestChrT *dest, size_t len,
                   StrView<ChrT, TraitT> source) noexcept {
    static_assert(sizeof(DestChrT) == sizeof(ChrT),
                  "Incorrect siz type for copy target");
    return TraitT::copy(reinterpret_cast<ChrT *>(dest), source.data(),
                        std::min(source.size() + 1, len));
}

}  // namespace rocketride::string

namespace rocketride {

#define Utf8len \
    ::rocketride::string::Strlen<::rocketride::Utf8Chr, std::char_traits<::rocketride::Utf8Chr>>
#define Utf8cmp \
    ::rocketride::string::Strcmp<::rocketride::Utf8Chr, std::char_traits<::rocketride::Utf8Chr>>
#define Utf8icmp \
    ::rocketride::string::Stricmp<::rocketride::Utf8Chr, std::char_traits<::rocketride::Utf8Chr>>
#define Utf8ncmp \
    ::rocketride::string::Strncmp<::rocketride::Utf8Chr, std::char_traits<::rocketride::Utf8Chr>>
#define Utf8cpy \
    ::rocketride::string::Strcpy<::rocketride::Utf8Chr, std::char_traits<::rocketride::Utf8Chr>>
#define Utf8chr \
    ::rocketride::string::Strchr<::rocketride::Utf8Chr, std::char_traits<::rocketride::Utf8Chr>>
#define Utf8cat \
    ::rocketride::string::Strcat<::rocketride::Utf8Chr, std::char_traits<::rocketride::Utf8Chr>>
#define Utf8eql \
    ::rocketride::string::Streql<::rocketride::Utf8Chr, std::char_traits<::rocketride::Utf8Chr>>
#define Utf8ieql \
    ::rocketride::string::Strieql<::rocketride::Utf8Chr, std::char_traits<::rocketride::Utf8Chr>>

#define Utf16len \
    ::rocketride::string::Strlen<::rocketride::Utf16Chr, std::char_traits<::rocketride::Utf16Chr>>
#define Utf16cmp \
    ::rocketride::string::Strcmp<::rocketride::Utf16Chr, std::char_traits<::rocketride::Utf16Chr>>
#define Utf16icmp \
    ::rocketride::string::Stricmp<::rocketride::Utf16Chr, std::char_traits<::rocketride::Utf16Chr>>
#define Utf16ncmp \
    ::rocketride::string::Strncmp<::rocketride::Utf16Chr, std::char_traits<::rocketride::Utf16Chr>>
#define Utf16cpy \
    ::rocketride::string::Strcpy<::rocketride::Utf16Chr, std::char_traits<::rocketride::Utf16Chr>>
#define Utf16chr \
    ::rocketride::string::Strchr<::rocketride::Utf16Chr, std::char_traits<::rocketride::Utf16Chr>>
#define Utf16cat \
    ::rocketride::string::Strcat<::rocketride::Utf16Chr, std::char_traits<::rocketride::Utf16Chr>>
#define Utf16eql \
    ::rocketride::string::Streql<::rocketride::Utf16Chr, std::char_traits<::rocketride::Utf16Chr>>
#define Utf16ieql \
    ::rocketride::string::Strieql<::rocketride::Utf16Chr, std::char_traits<::rocketride::Utf16Chr>>

#define Utf32len \
    ::rocketride::string::Strlen<::rocketride::Utf32Chr, std::char_traits<::rocketride::Utf32Chr>>
#define Utf32cmp \
    ::rocketride::string::Strcmp<::rocketride::Utf32Chr, std::char_traits<::rocketride::Utf32Chr>>
#define Utf32icmp \
    ::rocketride::string::Stricmp<::rocketride::Utf32Chr, std::char_traits<::rocketride::Utf32Chr>>
#define Utf32ncmp \
    ::rocketride::string::Strncmp<::rocketride::Utf32Chr, std::char_traits<::rocketride::Utf32Chr>>
#define Utf32cpy \
    ::rocketride::string::Strcpy<::rocketride::Utf32Chr, std::char_traits<::rocketride::Utf32Chr>>
#define Utf32chr \
    ::rocketride::string::Strchr<::rocketride::Utf32Chr, std::char_traits<::rocketride::Utf32Chr>>
#define Utf32cat \
    ::rocketride::string::Strcat<::rocketride::Utf32Chr, std::char_traits<::rocketride::Utf32Chr>>
#define Utf32eql \
    ::rocketride::string::Streql<::rocketride::Utf32Chr, std::char_traits<::rocketride::Utf32Chr>>
#define Utf32ieql \
    ::rocketride::string::Strieql<::rocketride::Utf32Chr, std::char_traits<::rocketride::Utf32Chr>>

#define Txtlen Utf8len
#define Txtcmp Utf8cmp
#define Txticmp Utf8icmp
#define Txtncmp Utf8ncmp
#define Txtcpy Utf8cpy
#define Txtchr Utf8chr
#define Txtcat Utf8cat
#define Txteql Utf8eql
#define Txtieql Utf8ieql

}  // namespace rocketride
