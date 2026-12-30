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

namespace rocketride::store::filter::azure {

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

    // The account label in the storage account's form, and each container
    // a name Azure takes: the same checks the node runs when it starts
    // (BlobConfig::__fromJson), reported here as the save's errors
    if (auto problem = BlobConfig::accountProblem(m_blobConfig.account);
        !problem.empty())
        MONERR(error, Ec::InvalidParam, problem);

    if (!m_blobConfig.deleted && m_blobConfig.containers.empty())
        MONERR(error, Ec::InvalidParam, "Containers are missing");

    for (const auto &container : m_blobConfig.containers)
        if (auto problem = BlobConfig::containerProblem(container);
            !problem.empty())
            MONERR(error, Ec::InvalidParam, problem, container);

    MONITOR(status,
            "Syntax only validation: access to the containers is checked "
            "when the pipeline runs.");

    // Run the parent's checks, syntax only (see above)
    return Parent::validateConfig(true);
}
}  // namespace rocketride::store::filter::azure
