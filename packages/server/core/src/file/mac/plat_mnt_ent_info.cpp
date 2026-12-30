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

#include <core.h>
using namespace rocketride;
using namespace rocketride::file;

namespace {

// Mac file system defaults for obtaining mounted file system information
constexpr auto MntEntryPath = "_PATH_MOUNTED";
constexpr auto MntDevPrefix = "/dev/"_tv;
constexpr auto MntSysBlockRemovablePrefix = "/sys/block/"_tv;
constexpr auto MntSysBlockRemovablePostfix = "/removable"_tv;

}  // namespace

namespace rocketride::file {

// Obtain refreshed information about the mounted file systems
std::shared_ptr<MntEntInfoCache> refreshMounting() noexcept {
    auto result = std::make_shared<MntEntInfoCache>();
    // TBD remove the related functions, not used anywhere
    return result;
}

}  // namespace rocketride::file
