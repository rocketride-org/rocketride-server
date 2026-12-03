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

//
// 	Global platform type definitions
//
#pragma once

namespace rocketride::plat {

// This enumeration is defined so that we can use the platform
// ids in various areas of our product that may have os specific
// resitrctions
APUTIL_DEFINE_ENUM(Type, 0, 3, Windows = _begin, Linux, Mac);

// This enumeration defines the OS class, useful for whether
// you need to change some behavior around windows vs unix
APUTIL_DEFINE_ENUM(Class, 0, 2, Win32 = _begin, Unix);

// Mapes an operating system string definition to a
// type enumeration value
inline std::optional<Type> mapName(iTextView str) noexcept {
    size_t enumIndex = 0;
    for (const auto &name : TypeNames) {
        if (name == str) return EnumFrom<Type>(enumIndex);
        enumIndex++;
    }
    return {};
}

#if ROCKETRIDE_PLAT_WIN
inline constexpr auto IsWindows = true;
inline constexpr auto IsUnix = false;
inline constexpr auto IsLinux = false;
inline constexpr auto IsMac = false;
inline constexpr auto CurrentType = Type::Windows;
inline constexpr auto CurrentClass = Class::Win32;
inline constexpr auto CurrentName = "win"sv;
inline constexpr auto PathCaseMode = false;
inline constexpr auto LibraryExtension = "dll"sv;

template <typename ChrT>
using PathTrait = string::NoCase<ChrT>;

#elif ROCKETRIDE_PLAT_LIN
inline constexpr auto IsWindows = false;
inline constexpr auto IsUnix = true;
inline constexpr auto IsLinux = true;
inline constexpr auto IsMac = false;
inline constexpr auto CurrentType = Type::Linux;
inline constexpr auto CurrentClass = Class::Unix;
inline constexpr auto CurrentName = "lin"sv;
inline constexpr auto PathCaseMode = true;
inline constexpr auto LibraryExtension = "so"sv;

template <typename ChrT>
using PathTrait = string::Case<ChrT>;
#elif ROCKETRIDE_PLAT_MAC
inline constexpr auto IsWindows = false;
inline constexpr auto IsUnix = true;
inline constexpr auto IsLinux = false;
inline constexpr auto IsMac = true;
inline constexpr auto CurrentType = Type::Mac;
inline constexpr auto CurrentClass = Class::Unix;
inline constexpr auto CurrentName = "mac"sv;
inline constexpr auto PathCaseMode = false;
inline constexpr auto LibraryExtension = "dylib"sv;

template <typename ChrT>
using PathTrait = string::NoCase<ChrT>;
#else
#error "Unsupported platform"
#endif

#ifdef ROCKETRIDE_BUILD_DEBUG
inline constexpr auto IsDebug = true;
inline constexpr auto IsRelease = false;
#else
inline constexpr auto IsDebug = false;
inline constexpr auto IsRelease = true;
#endif

}  // namespace rocketride::plat
