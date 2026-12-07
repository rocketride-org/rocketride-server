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

//-----------------------------------------------------------------------------
// EGRESS CONNECT: a pre-authenticated URL reached through the proxy's
// open-egress (CONNECT) listener, carrying the node's label
//
// Some providers hand out URLs whose secret is the URL itself: SharePoint's
// download and upload URLs (*.sharepoint.com). Such a request must never
// carry Authorization, so it cannot go through the relay, which writes the
// connection's key into every request. It goes through a CONNECT tunnel
// instead, as ai.egress.client.open_egress_client sends it:
//
//  - the CONNECT carries `Proxy-Authorization: Bearer <label>` and
//    `x-rr-engine: <token>`, and `x-rr-binding: <correlationId>`, the
//    binding current on the thread, or `-` when none is (R396;
//    egress::sentBinding)
//    (ai/egress/connect.py), so the proxy knows the
//    control asking. Today its listener runs DefaultPolicy
//    (ai/egress/service.py): it refuses a request with no label (outside
//    the platform hosts), a label the calling engine does not hold, and a
//    destination that is not a public address. Rules per connection type
//    (the hosts `microsoft` may reach) come with the proxy's policy
//    wiring; this client keeps no host list of its own;
//  - the tunnel carries the request end to end (TLS to the destination),
//    with neither header, no Authorization and no x-rr-credential; the URL
//    is https (http only to a loopback host, for the tests' stand-in) and
//    carries no user, password or login options;
//  - redirects are never followed, and the engine's HTTPS_PROXY,
//    HTTP_PROXY and NO_PROXY are ignored: the tunnel is always this one.
//
// No error names the token or the label, nor the URL's path, query or
// userinfo (where its secret sits): only the host.
//-----------------------------------------------------------------------------

namespace engine::egress {

/// Request headers, in the order sent
using HttpHeaders = std::vector<std::pair<Text, Text>>;

/// Receives a successful response's body, piece by piece; an error stops
/// the transfer and is what the call returns
using ConnectSink = std::function<Error(InputData)>;

//-------------------------------------------------------------------------
/// @details
///		What the destination answered through the tunnel
//-------------------------------------------------------------------------
struct ConnectResponse {
    /// The destination's HTTP status
    long status = 0;

    /// The response headers, names lower case (the last of a repeated one)
    std::map<Text, Text> headers;

    /// The body when it did not go to a sink: a PUT's reply, or the reply
    /// to a GET that did not succeed (2xx). Bounded; see MaxConnectBody
    Text body;

    /// The body reached MaxConnectBody: the transfer was stopped there,
    /// and body holds its first MaxConnectBody bytes
    bool truncated = false;
};

/// The most of a body ConnectResponse::body keeps; at the cap the transfer
/// stops. A 2xx GET's body goes to the sink, and is not capped
inline constexpr size_t MaxConnectBody = 1024 * 1024;

/// GET a pre-authenticated URL through the CONNECT listener. A 2xx body goes
/// to the sink, any other into the response. Headers (a Range, say) may not
/// be empty, nor name credentials (Authorization, Proxy-*), the request's
/// framing (Host, Content-Length, Transfer-Encoding, Connection, TE,
/// Upgrade, Keep-Alive, Trailer, Expect) or the proxy's own x-rr-* headers
ROCKETRIDE_CORE_API ErrorOr<ConnectResponse> connectGet(
    const NodeCredential &credential, TextView url, const ConnectSink &sink,
    const HttpHeaders &headers = {}) noexcept;

/// PUT a body to a pre-authenticated URL through the CONNECT listener (an
/// upload session's part, with its Content-Range). The reply's body is in
/// the response. Headers as for connectGet
ROCKETRIDE_CORE_API ErrorOr<ConnectResponse> connectPut(
    const NodeCredential &credential, TextView url, InputData body,
    const HttpHeaders &headers = {}) noexcept;

}  // namespace engine::egress
