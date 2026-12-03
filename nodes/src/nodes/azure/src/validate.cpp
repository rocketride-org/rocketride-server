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

#include "azure.hpp"

namespace engine::store::filter::azure {

//-------------------------------------------------------------------------
/// @details
///		Validates the node's own settings: the account label and the
///		containers, each a valid container name. Syntax only, whatever is
///		asked: the storage account is reached through the egress proxy,
///		which a validation may have none of, so access is checked when the
///		pipeline runs (the proxy refuses a container the connection does
///		not allow)
///	@param[in]	syntaxOnly
///		Only do a syntax verification
//-------------------------------------------------------------------------
Error IFilterEndpoint::validateConfig(bool syntaxOnly) noexcept {
    // Every validation is syntax only (see above)
    (void)syntaxOnly;

    // Verify the basic settings: the account label and the containers
    const auto verifySettings = localfcn()->Error {
        if (!m_blobConfig.account)
            MONERR(error, Ec::InvalidParam, "Account label is missing");

        if (!m_blobConfig.deleted && m_blobConfig.containers.empty())
            MONERR(error, Ec::InvalidParam, "Containers are missing");

        return {};
    };

    // Verify each container name: a valid DNS name containing only
    // lowercase letters, numbers and hyphens
    const auto verifyContainer = localfcn(const Text &container)->Error {
        const auto lowerCaseOrNum = localfcn(TextChr chr)->bool {
            return (chr >= 'a' && chr <= 'z') || (chr >= '0' && chr <= '9');
        };
        const auto isHyphen = localfcn(TextChr chr)->bool {
            return (chr == '-');
        };

        // Verify the container size
        if (container.size() < 3) {
            MONERR(error, Ec::InvalidParam,
                   "Container name must be at least 3 characters");
            return {};
        }
        if (container.size() > 63) {
            MONERR(error, Ec::InvalidParam,
                   "Container name must be at most 63 characters");
        }

        // Name must start or end with a lowercase letter or a number
        if (!(lowerCaseOrNum(container[0]) &&
              lowerCaseOrNum(*container.rbegin()))) {
            MONERR(error, Ec::InvalidParam,
                   "Container name must start with a lowercase letter or "
                   "number");
        }

        // Name can contain only lowercase letters, numbers or '-' followed
        // by letter or a number
        for (size_t i = 0; i < container.size(); ++i) {
            if (lowerCaseOrNum(container[i])) {
                continue;
            } else if (isHyphen(container[i])) {
                ++i;
                if (i < container.size() && lowerCaseOrNum(container[i])) {
                    continue;
                } else {
                    MONERR(error, Ec::InvalidParam,
                           "Container name can only contain a hyphen "
                           "followed by letter or number");
                    break;
                }
            } else {
                MONERR(error, Ec::InvalidParam,
                       "Container name can only contain lowercase a-z, a "
                       "hyphen or a number");
                break;
            }
        }

        return {};
    };

    // Run the verifications
    if (auto ccode = verifySettings()) return ccode;
    for (const auto &container : m_blobConfig.containers)
        if (auto ccode = verifyContainer(container)) return ccode;
    MONITOR(status,
            "Syntax only validation: access to the containers is checked "
            "when the pipeline runs.");

    // Run the parent's checks, syntax only (see above)
    return Parent::validateConfig(true);
}
}  // namespace engine::store::filter::azure
