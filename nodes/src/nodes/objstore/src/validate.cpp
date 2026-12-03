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

    // Amazon S3's own naming rules, for the aws service only: 3 to 63
    // characters, dot-separated labels of lowercase letters, digits and
    // hyphens, each label starting and ending with a letter or digit, and
    // never an IP address. An S3-compatible store (objstore) keeps the
    // looser check above: its names are the store's to rule on (R333)
    const auto verifyAwsBucket = localfcn()->Error {
        const auto letterOrDigit = localfcn(TextChr chr)->bool {
            return (chr >= 'a' && chr <= 'z') || (chr >= '0' && chr <= '9');
        };
        for (const auto &bucket : m_storeConfig.buckets) {
            if (bucket.size() < 3 || bucket.size() > 63)
                return APERR(
                    Ec::Error,
                    "An Amazon S3 bucket name is 3 to 63 characters:", bucket);
            // Checked whole, before the split: split drops an empty label
            if (bucket.front() == '.' || bucket.back() == '.' ||
                bucket.find("..") != Text::npos)
                return APERR(Ec::Error,
                             "An Amazon S3 bucket name cannot start or end "
                             "with a period, or hold two in a row:",
                             bucket);
            auto labels = bucket.split('.');
            bool numeric = labels.size() == 4;
            for (const auto &label : labels) {
                if (!letterOrDigit(label.front()) ||
                    !letterOrDigit(label.back()))
                    return APERR(Ec::Error,
                                 "Each part of an Amazon S3 bucket name "
                                 "starts and ends with a lowercase letter or "
                                 "a number:",
                                 bucket);
                for (const auto chr : label) {
                    if (!letterOrDigit(chr) && chr != '-')
                        return APERR(Ec::Error,
                                     "An Amazon S3 bucket name can only hold "
                                     "lowercase a-z, numbers, hyphens and "
                                     "periods:",
                                     bucket);
                    if (chr < '0' || chr > '9') numeric = false;
                }
            }
            if (numeric)
                return APERR(Ec::Error,
                             "An Amazon S3 bucket name cannot be an IP "
                             "address:",
                             bucket);
        }
        return {};
    };

    // Run the verifications
    if (auto ccode = verifyBucket()) return ccode;
    if (m_type == "aws")
        if (auto ccode = verifyAwsBucket()) return ccode;

    // Run the test if needed
    return Parent::validateConfig(syntaxOnly);
}
}  // namespace engine::store::filter::baseObjectStore
