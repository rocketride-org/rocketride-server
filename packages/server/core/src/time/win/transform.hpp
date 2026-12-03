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

// Converts a file time to a SystemStamp
inline void __transform(const FILETIME &fileTime, time::SystemStamp &stamp) {
    uint64_t t =
        ((uint64_t)fileTime.dwHighDateTime) << 32 | fileTime.dwLowDateTime;
    long long uTime = (t / 10000000) - 11644473600;
    stamp = time::Clock::System::from_time_t(uTime < 0 ? 0 : uTime);
}

// Converts a unix epoch time to a file time
inline void __transform(const time::SystemStamp &stamp, FILETIME &fileTime) {
    auto unixTime =
        time::duration_cast<time::seconds>(stamp.time_since_epoch()).count();

    uint64_t ll = (unixTime * 10000000) + 116444736000000000;

    fileTime.dwLowDateTime = ll & 0x00000000FFFFFFFF;
    fileTime.dwHighDateTime = ll >> 32;
}

}  // namespace rocketride