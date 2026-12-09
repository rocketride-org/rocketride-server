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
///		Whether a failed request is the storage account's own 404: the
///		blob or container is not there. Only that reads as gone. A 401, a
///		403, a 400, any other status and a transport failure (no response
///		at all) say nothing about the blob: they are errors, never a
///		deletion, or anything that syncs deletions would act on files that
///		are still there.
///
///		There is no longer anything between the node and the account, so a
///		404 WITH a response is the account's. It used to have to be told
///		apart from a 404 the proxy marked as its own refusal
///	@param[in]	failure
///		The SDK's exception
//-------------------------------------------------------------------------
inline bool providerNotFound(
    const Azure::Core::RequestFailedException &failure) noexcept {
    if (failure.StatusCode != Azure::Core::Http::HttpStatusCode::NotFound)
        return false;
    return failure.RawResponse != nullptr;
}

//-------------------------------------------------------------------------
/// @details
///		One error for a failed request, in the ACCOUNT's own terms.
///
///		There is nothing between the node and the storage account now, so
///		every failure is the account's: its status decides whether this
///		was a refusal (401, 403) or something else, and its own text is
///		what the person reads. The proxy used to sit in the middle and
///		mark its refusals with a header and a sentence of its own, and
///		this function used to prefer that sentence; with the proxy gone
///		there is no second opinion to prefer.
///
///		A failure with NO response at all is a transport failure - the
///		account could not be reached, or did not answer - and the most
///		common cause of one against a private endpoint is a certificate
///		the engine does not trust, so that case still says where to put
///		the CA. It names the connection's two fields and no value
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

    // No response at all: nothing reached the account, or nothing came
    // back. A private CA that the engine does not trust lands here, and it
    // is the one cause a person can act on, so it is named
    if (!failure.RawResponse)
        return APERRLL(
            Error, Ec::RequestFailed, location, desc,
            // THE ADVICE NO LONGER OFFERS THE OFF SWITCH, because there is
            // none: a connection cannot turn the certificate check off any
            // more, and a stored "false" from before the removal means
            // nothing. A self-signed account is its own authority, so its
            // certificate goes in the same field a private CA's does
            _ts(": the storage account could not be reached: ", failure.what(),
                ". For an account behind a private CA, or a self-signed "
                "account, give that certificate in its Azure Blob Storage "
                "connection's CA certificate (optional) field in Settings > "
                "Agent Connections. Certificate verification can no longer "
                "be turned off"));

    const bool refused = failure.StatusCode == HttpStatusCode::Unauthorized ||
                         failure.StatusCode == HttpStatusCode::Forbidden;

    // A REFUSAL WITH NO BODY TO EXPLAIN IT. A HEAD's answer carries none,
    // so the account names neither a code nor a reason. The proxy used to
    // supply a sentence in a header of its own; with it gone the node says
    // what the status means itself, rather than handing the person a bare
    // status and nothing to act on. No second request is made to find out
    // more, and the wording is the shape the object store node uses for
    // the same case
    if (failure.RawResponse->GetBody().empty()) {
        // THE ACCOUNT'S OWN ERROR CODE, when it sent one: a HEAD carries
        // no body, but x-ms-error-code is a header and the SDK reads it
        // into ErrorCode - so "AuthorizationFailure" or "AccountIsDisabled"
        // is the one actionable detail available here, and dropping it left
        // the person with a bare status
        const Text code{failure.ErrorCode};
        const Text named = code.empty() ? Text{} : _ts(", ", code);
        if (refused)
            return APERRLL(
                Error, Ec::NoPermissions, location, desc,
                _ts(": the storage account refused this request (HTTP ",
                    _cast<int>(failure.StatusCode), named,
                    "); check the connection's key and its permissions on "
                    "this container"));
        return APERRLL(Error, Ec::Exception, location, desc,
                       _ts(": the storage account answered HTTP ",
                           _cast<int>(failure.StatusCode), named,
                           " with no response body"));
    }

    return APERRLL(Error, refused ? Ec::NoPermissions : Ec::Exception, location,
                   desc, failure.what());
}

//-------------------------------------------------------------------------
/// @details
///		EVERY SDK CALL'S FAILURE COMES THROUGH HERE, and a failed REQUEST
///		is mapped by requestError above - the account's status decides the
///		code and its own text is what the person reads.
///
///		It used to answer every exception alike with Ec::Exception, and
///		requestError was reached from three call sites only (a stat, a
///		read, one upload). So a scan, a delete, a change check, an access
///		policy read and every other upload turned the account's 403 into
///		an Exception, and - worse for the person - a store behind a CA the
///		engine does not trust gave the SDK's raw text with no sentence
///		naming the CA field or the verification switch, because that
///		sentence is requestError's.
///
///		The catch-all is last and matters: these functions are noexcept,
///		so an exception that is not a std::exception would otherwise
///		terminate the engine rather than fail the call
///	@param[in]	location
///		Where it failed
///	@param[in]	desc
///		What was being done
///	@param[in]	call
///		The SDK call
///	@param[in]	args
///		Its arguments
//-------------------------------------------------------------------------
template <typename Call, typename... Args>
inline Error callAndCatch(Location location, TextView desc, const Call &call,
                          Args &...args) noexcept {
    try {
        std::invoke(call, args...);
        return {};
    } catch (const Azure::Core::RequestFailedException &failure) {
        return requestError(location, desc, failure);
    } catch (const std::exception &e) {
        return APERRLL(Error, Ec::Exception, location, desc, e);
    } catch (...) {
        return APERRLL(Error, Ec::Exception, location, desc,
                       ": the Azure SDK failed in a way it does not describe");
    }
}

}  // namespace engine::store::filter::azure
