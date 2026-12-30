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

namespace rocketride::test {
//-----------------------------------------------------------------------------
/// @details
///		Raises the stop (the global cancel) for its scope, as a SIGTERM
///		would, without globalCancel(), which also arms a process-exit
///		failsafe. The suite's monitor thread ends for good once it sees the
///		stop, so the monitor installed when this is made is paused for the
///		scope and started again after it
//-----------------------------------------------------------------------------
class TestStop {
public:
    // raise: false leaves raising the stop to the test, inside the scope
    explicit TestStop(bool raise = true) noexcept;
    ~TestStop() noexcept;

    TestStop(const TestStop &) = delete;
    TestStop &operator=(const TestStop &) = delete;

private:
    monitor::Monitor *m_monitor;
};
}  // namespace rocketride::test
