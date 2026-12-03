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

#include <azure/core/exception.hpp>
#include <azure/core/http/raw_response.hpp>

namespace engine::store::filter::azure {

//-------------------------------------------------------------------------
/// @details
///		The header the egress proxy marks its own refusals with
///		(ai.egress.http_relay: x-rr-proxy: refused)
//-------------------------------------------------------------------------
_const auto ProxyRefusalHeader = "x-rr-proxy";

//-------------------------------------------------------------------------
/// @details
///		Whether a failed request is the storage account's own 404: the
///		blob or container is not there. Only that reads as gone. A 404
///		the proxy marks as its refusal, a 401, a 403, a 400, any other
///		status and a transport failure (no response at all) say nothing
///		about the blob: they are errors, never a deletion, or anything that
///		syncs deletions would act on files that are still there
///	@param[in]	failure
///		The SDK's exception
//-------------------------------------------------------------------------
inline bool providerNotFound(
    const Azure::Core::RequestFailedException &failure) noexcept {
    if (failure.StatusCode != Azure::Core::Http::HttpStatusCode::NotFound)
        return false;
    if (!failure.RawResponse) return false;
    const auto &headers = failure.RawResponse->GetHeaders();
    return headers.find(ProxyRefusalHeader) == headers.end();
}

//-------------------------------------------------------------------------
/// @details
///		A failed request as this node's error: no permission for a 401 or
///		403 (the proxy's refusal, or the account's), else the exception
///	@param[in]	location
///		Where it failed
///	@param[in]	desc
///		What was being done
///	@param[in]	failure
///		The SDK's exception
//-------------------------------------------------------------------------
inline Error requestError(
    Location location, TextView desc,
    const Azure::Core::RequestFailedException &failure) noexcept {
    using Azure::Core::Http::HttpStatusCode;
    const bool refused =
        failure.StatusCode == HttpStatusCode::Unauthorized ||
        failure.StatusCode == HttpStatusCode::Forbidden ||
        (failure.RawResponse &&
         failure.RawResponse->GetHeaders().count(ProxyRefusalHeader) != 0);
    return APERRLL(Error, refused ? Ec::NoPermissions : Ec::Exception, location,
                   desc, failure.what());
}

//// Bridge the azure namespace
template <typename Call, typename... Args>
inline Error callAndCatch(Location location, TextView desc, const Call &call,
                          Args &...args) noexcept {
    try {
        std::invoke(call, args...);
        return {};
    } catch (const std::exception &e) {
        return APERRLL(Error, Ec::Exception, location, desc, e);
    }
}

}  // namespace engine::store::filter::azure
