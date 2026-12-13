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

namespace rocketride::task {
//-------------------------------------------------------------------------
// We use the store ** A LOT **, so include it
//-------------------------------------------------------------------------
using namespace rocketride::store;
}  // namespace rocketride::task

//-----------------------------------------------------------------------------
// Includes all the header files to support the rocketride::task namespace
//-----------------------------------------------------------------------------
#include "./core/task.hpp"
#include "./core/pipetask.hpp"

#include "./pipe/action.base_copy.hpp"
#include "./pipe/action.copy.hpp"
#include "./pipe/action.export.hpp"
#include "./pipe/action.remove.hpp"
#include "./pipe/action.verify.hpp"
#include "./pipe/action.transform.hpp"
#include "./pipe/classify.hpp"
#include "./pipe/instance.hpp"
#include "./pipe/pipeline.hpp"
#include "./pipe/stat.hpp"
#include "./pipe/update_objects.hpp"
#include "./pipe/permissions.hpp"

#include "./tasks/classify_files.hpp"
#include "./tasks/configure_service.hpp"
#include "./tasks/exec.hpp"
#include "./tasks/generate_key.hpp"
#include "./tasks/monitor_test.hpp"
#include "./tasks/scan_catalog.hpp"
#include "./tasks/scan_console.hpp"
#include "./tasks/commit_scan.hpp"
#include "./tasks/search_batch.hpp"
#include "./tasks/services.hpp"
#include "./tasks/sysinfo.hpp"
#include "./tasks/tokenize.hpp"
#include "./tasks/transform.hpp"
#include "./tasks/validate_regex.hpp"

namespace rocketride::task {
//-------------------------------------------------------------------------
// We use the store ** A LOT **, so include it
//-------------------------------------------------------------------------
using namespace rocketride::store;

//-------------------------------------------------------------------------
// The main core task runner
//-------------------------------------------------------------------------
Error Main() noexcept;

//-------------------------------------------------------------------------
// Init/deinit for the task manager
//-------------------------------------------------------------------------
Error init() noexcept;
void deinit() noexcept;

//-------------------------------------------------------------------------
// Default _tsbo flags
//-------------------------------------------------------------------------
inline constexpr auto DefFormatFlags =
    Format::NOFAIL | Format::APPEND | Format::DOUBLE_DELIMOK;

//-------------------------------------------------------------------------
// Default _tsbo options
//-------------------------------------------------------------------------
static inline FormatOptions defFormatOptions(
    uint32_t additionalFlags = {}) noexcept {
    return {DefFormatFlags | additionalFlags, 0, '*'};
}
}  // namespace rocketride::task
