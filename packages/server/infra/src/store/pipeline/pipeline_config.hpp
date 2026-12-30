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

namespace rocketride::store::pipeline {

/**
 * @brief PipelineConfig class for managing pipeline configurations.
 */
class PipelineConfig {
public:
    ROCKETRIDE_CORE_API explicit PipelineConfig(json::Value root = {}) noexcept;

    json::Value &root() noexcept { return m_root; }
    void setRoot(json::Value root) noexcept;
    json::Value &components() noexcept {
        return m_root["pipeline"]["components"];
    }

    /**
     * @brief Whether a component entry is a note, not a node.
     *
     * @details The canvas keeps a sticky note in a pipeline's components, so
     * the document it saves holds its notes: an entry whose provider is
     * "annotation". It names no service and is never built: no input or
     * control reaches it, so the stack walk never meets it. A check that
     * judges a component as a node passes over it. The provider is what
     * tells: it is the one field every reader of a component already reads,
     * and a pipeline written without the canvas has no `ui`.
     *
     * @param component One entry of the pipeline's components.
     */
    static bool isNote(const json::Value &component) noexcept {
        return component.isObject() &&
               component.lookup<Text>("provider", "") == "annotation";
    }
    bool hasSource() const noexcept;
    json::Value &source() noexcept { return components()[m_sourcePos]; }
    json::Value &sourceConfig() noexcept { return source()["config"]; }
    json::Value &targetConfig() noexcept;

    Error validate(bool sourceRequired = true) noexcept;
    static Error validateComponent(const json::Value &component) noexcept;

    static void addError(json::Value &root, const Error &ccode,
                         TextView id = {}) noexcept;
    void addError(const Error &ccode, TextView id = {}) noexcept;

private:
    json::Value m_root;
    json::Value::ArrayIndex m_sourcePos = 0;
    json::Value m_targetConfig;
};

}  // namespace rocketride::store::pipeline
