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

#include <infra.h>
#include <index/index.h>

// The index's tasks, out of task.hpp as they need ICU
#include "../tasks/search_batch.hpp"
#include "../tasks/tokenize.hpp"

namespace rocketride::task {

Error init() noexcept {
    // Register our job factories
    auto ccode = Factory::registerFactory(
        // Pipe oriented tasks
        task::action::copy::Task::Factory, task::action::export_::Task::Factory, task::action::remove::Task::Factory,
        task::action::verify::Task::Factory, task::action::transform::Task::Factory, task::classify::Task::Factory,
        task::instance::Task::Factory, task::stat::Task::Factory, task::transform::Task::Factory,
        task::update_objects::Task::Factory, task::permissions::Task::Factory, task::pipeline::Task::Factory,

        // Non-pipe oriented tasks
        task::classify_files::Task::Factory, task::configure_service::Task::Factory, task::exec::Task::Factory,
        task::generate_key::Task::Factory, task::monitor_test::Task::Factory, task::scan::catalog::Task::Factory,
        task::scan::console::Task::Factory, task::commit_scan::Task::Factory, task::search_batch::Task::Factory,
        task::services::Task::Factory, task::sysinfo::Task::Factory, task::tokenize::Task::Factory,
        task::validate_regex::Task::Factory);

    if (ccode) {
        deinit();
        return ccode;
    }

    return {};
}

void deinit() noexcept {
    // Register our job factories
    Factory::deregisterFactory(
        // Pipe oriented tasks
        task::action::copy::Task::Factory, task::action::export_::Task::Factory, task::action::remove::Task::Factory,
        task::action::verify::Task::Factory, task::action::transform::Task::Factory, task::classify::Task::Factory,
        task::instance::Task::Factory, task::stat::Task::Factory, task::transform::Task::Factory,
        task::update_objects::Task::Factory, task::permissions::Task::Factory, task::pipeline::Task::Factory,

        // Non-pipe oriented tasks
        task::classify_files::Task::Factory, task::configure_service::Task::Factory, task::exec::Task::Factory,
        task::generate_key::Task::Factory, task::monitor_test::Task::Factory, task::scan::catalog::Task::Factory,
        task::scan::console::Task::Factory, task::commit_scan::Task::Factory, task::search_batch::Task::Factory,
        task::services::Task::Factory, task::sysinfo::Task::Factory, task::tokenize::Task::Factory,
        task::validate_regex::Task::Factory);
}

}  // namespace rocketride::task
