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

namespace rocketride::stream::keystorefile {
//-------------------------------------------------------------------------
///	@details
///		The trace flag for this component
//-------------------------------------------------------------------------
inline constexpr auto Level = Lvl::KeyStoreFile;

//-------------------------------------------------------------------------
///	@details
///		The type of this stream
//-------------------------------------------------------------------------
inline constexpr auto Type = "kvsfile"_itv;

//-------------------------------------------------------------------------
// Register the protocol config with the Url system. This
// allows call Url::toPath(...), Url::toUrl(...), etc
//-------------------------------------------------------------------------
#ifndef ROCKETRIDE_CORE_IMPORT
static genericfile::GenericFileUrlConfig urlConfig{Type, Level};
#endif

//-------------------------------------------------------------------------
/// @details
///		Define the actual stream interface for the keystorefile:// endpoint.
//-------------------------------------------------------------------------
using KeyStoreFile = genericfile::GenericFileStream<Type, Level>;
}  // namespace rocketride::stream::keystorefile
