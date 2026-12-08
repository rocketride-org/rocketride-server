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
///		The header the egress proxy names a refusal's code and sentence in
///		as well ("<code>: <sentence>"), for an answer with no body (a HEAD)
//-------------------------------------------------------------------------
_const auto ProxyReasonHeader = "x-rr-proxy-error";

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
///		The egress proxy's own reason for refusing a failed request: its
///		sentence (its code when it gave none), from its JSON body
///		({"error": <code>, "message": <sentence>}) or, when the answer has
///		no body (a HEAD), from ProxyReasonHeader ("<code>: <sentence>"),
///		kept to printable ASCII and 300 characters. Worded as the Python
///		nodes word it (ai.egress.client.proxy_refusal): the proxy's
///		sentence, never the transport's text or the proxy's address. Empty
///		when the proxy did not refuse it (no x-rr-proxy: refused). Its sentence
///names why (a container 		the connection does not list, a blob name that climbs
///above its 		container with "..", R261)
///	@param[in]	failure
///		The SDK's exception
//-------------------------------------------------------------------------
inline Text proxyRefusal(
    const Azure::Core::RequestFailedException &failure) noexcept {
    if (!failure.RawResponse) return {};
    const auto &headers = failure.RawResponse->GetHeaders();
    const auto found = headers.find(ProxyRefusalHeader);
    if (found == headers.end() || found->second != "refused") return {};

    const auto printable = [](const json::Value &value) {
        Text out;
        if (!value.isString()) return out;
        for (const auto chr : value.asString()) {
            if (out.size() >= 300) break;
            if (chr >= 0x20 && chr < 0x7f) out += chr;
        }
        return out;
    };
    const auto &body = failure.RawResponse->GetBody();
    if (auto parsed = json::parse(Text{body.begin(), body.end()});
        parsed && parsed->isObject()) {
        if (auto message = printable((*parsed)["message"])) return message;
        if (auto code = printable((*parsed)["error"])) return code;
    }

    // A HEAD's answer has no body (a stat): the proxy names it in a header
    // too, "<code>: <sentence>"
    const auto reason = headers.find(ProxyReasonHeader);
    if (reason == headers.end()) return {};
    const auto text = printable(json::Value{reason->second});
    const auto colon = text.find(": ");
    return colon == Text::npos ? text : Text{text.substr(colon + 2)};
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
    if (auto reason = proxyRefusal(failure)) {
        // A storage account the proxy could not reach, or that did not
        // answer in time, was never refused: said so, with the proxy's cause
        // (O16: a TLS check, DNS, a refused connection, a timeout). A failed
        // TLS check names the connection's two fields that settle it (O7)
        if (failure.StatusCode == HttpStatusCode::BadGateway ||
            failure.StatusCode == HttpStatusCode::GatewayTimeout) {
            const bool tls = reason.find("TLS") != Text::npos;
            return APERRLL(
                Error, Ec::RequestFailed, location, desc,
                _ts(": the storage account could not be reached through the "
                    "egress proxy: ",
                    reason,
                    tls ? _ts(". For an account behind a private CA, give "
                              "that CA in its Azure Blob Storage connection's "
                              "CA certificate (optional) field in Settings > "
                              "Agent Connections; only for a self-signed "
                              "one, turn off Verify the storage account's "
                              "certificate")
                        : Text{}));
        }
        return APERRLL(Error, Ec::NoPermissions, location, desc,
                       _ts(": refused by the egress proxy: ", reason));
    }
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
