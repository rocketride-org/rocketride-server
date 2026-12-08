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

namespace engine::store::pipeline {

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
    bool hasSource() const noexcept;
    json::Value &source() noexcept { return components()[m_sourcePos]; }
    json::Value &sourceConfig() noexcept { return source()["config"]; }
    json::Value &targetConfig() noexcept;

    Error validate(bool sourceRequired = true) noexcept;
    static Error validateComponent(const json::Value &component) noexcept;
    static Error validateSecureParameters(const json::Value &section) noexcept;
    static Error upgradeComponent(json::Value &component, int version) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		A STORED SEALED VALUE IS NO LONGER RESTORED, so a setting that
    ///		exists ONLY as a sealed value cannot be run: the engine would
    ///		start it with nothing where its secret should be. Such a config
    ///		is refused, naming the node and the setting, so the person is
    ///		told to enter the value again or point the node at a
    ///		connection.
    ///
    ///		A block whose listed settings all have a plain value beside
    ///		them is NOT refused: nothing is missing, and the block is
    ///		simply ignored. The block's own SHAPE is
    ///		validateSecureParameters' business, and a malformed one is
    ///		refused there rather than skipped here.
    ///
    ///		One function, THREE callers: the config read, where a stored
    ///		pipeline reaches the engine; the shape gate both validate forms
    ///		go through, so a person sees it when they validate or save and
    ///		not first at a run; and a node's global, which is the last
    ///		place before the node runs. Validate has no call of its own
    ///		beyond the gate's - a second one there could never fire,
    ///		because the gate returns on this error
    ///	@param[in]	section
    ///		A component's config object, the root of the stored tree
    ///	@param[in]	node
    ///		The node to name in the refusal; empty for none
    //-----------------------------------------------------------------
    static Error refuseSealedOnlyValues(const json::Value &section,
                                        TextView node = {}) noexcept;

    static void addError(json::Value &root, const Error &ccode,
                         TextView id = {}) noexcept;
    void addError(const Error &ccode, TextView id = {}) noexcept;

private:
    json::Value m_root;
    json::Value::ArrayIndex m_sourcePos = 0;
    json::Value m_targetConfig;
};

}  // namespace engine::store::pipeline
