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
#include "base.hpp"

namespace engine::store::filter::baseObjectStore {
class IBaseInstance;

//-------------------------------------------------------------------------
/// @details
///		This function will validate the buckets the node lists: each one
///     a single bucket's name, which the node's S3 connection can grant.
///     It is a syntax check only, run or not: validation runs where no
///     egress proxy may be installed, so the store is first reached when
///     the node runs, through the proxy, and a bucket the connection does
///     not grant is refused there
///	@param[in]	syntaxOnly
///		Perform a syntax check only
//-------------------------------------------------------------------------
Error IBaseEndpoint::validateConfig(bool syntaxOnly) noexcept {
    // Verify each bucket's name: one name, never a pattern or a path. The
    // include paths were checked against the list when the config was read
    const auto verifyBucket = localfcn()->Error {
        for (const auto &bucket : m_storeConfig.buckets) {
            if (bucket.size() > 255)
                return APERR(Ec::Error, "Bucket name is too long", bucket);
            if (bucket == "." || bucket == "..")
                return APERR(Ec::Error, "A bucket name cannot be", bucket);
            for (const auto chr : bucket) {
                if (chr == '*' || chr == '?' || chr == '[' || chr == ']' ||
                    chr == '!')
                    return APERR(Ec::Error,
                                 "A bucket name is one bucket, never a "
                                 "pattern:",
                                 bucket);
                if (chr == '/' || chr == '\\' || chr == '%' ||
                    _cast<unsigned char>(chr) < 0x20 || chr == 0x7f)
                    return APERR(Ec::Error,
                                 "A bucket name cannot hold '/', '\\', '%' or "
                                 "a control character:",
                                 bucket);
            }
        }
        return {};
    };

    // Run the verifications
    if (auto ccode = verifyBucket()) return ccode;

    // Run the test if needed
    return Parent::validateConfig(syntaxOnly);
}
}  // namespace engine::store::filter::baseObjectStore
