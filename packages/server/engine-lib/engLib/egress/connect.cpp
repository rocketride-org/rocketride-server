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

#include <engLib/eng.h>

#include <curl/curl.h>

namespace engine::egress {
namespace {

//-------------------------------------------------------------------------
// CONSTANTS: the same limits as ai.egress.client.CLIENT_TIMEOUT
//-------------------------------------------------------------------------

/// Seconds to reach the proxy and have it open the tunnel
constexpr long TunnelConnectSeconds = 10;

/// Seconds with no byte moving before a transfer is given up (the read and
/// write limit); a 50 MB part may take longer than that in all, never idle
constexpr long TunnelIdleSeconds = 300;

/// The headers a caller may never set on a tunnelled request: credentials
/// (a pre-authenticated URL carries its own, in the URL), the proxy's own
/// headers (the binding, R396, among them), and the request's framing,
/// which libcurl writes. Every proxy-* header is refused too
/// (TunnelReservedPrefix)
constexpr std::array<const char *, 12> TunnelReservedHeaders{
    "authorization",  "host",       "content-length", "transfer-encoding",
    "connection",     "te",         "upgrade",        "keep-alive",
    "trailer",        "expect",     CredentialHeader, BindingHeader};

/// The proxy's own headers: any name starting so is refused
constexpr char TunnelReservedPrefix[] = "proxy-";

/// x-rr-engine, refused with the list above
constexpr const char *TunnelReservedEngine = EngineHeader;

/// name, lower case
Text tunnelLower(TextView name) noexcept {
    Text lower{name};
    std::transform(lower.begin(), lower.end(), lower.begin(),
                   [](unsigned char c) { return (char)std::tolower(c); });
    return lower;
}

/// A header name is an RFC 9110 token: visible ASCII, no separators
bool tunnelIsToken(TextView name) noexcept {
    if (name.empty()) return false;
    for (unsigned char c : name) {
        if (c <= 0x20 || c >= 0x7f) return false;
        if (std::strchr("()<>@,;:\\\"/[]?={}", c)) return false;
    }
    return true;
}

/// Does text hold a CR, an LF or a NUL?
bool tunnelHasBreak(TextView text) noexcept {
    return text.find_first_of(TextView{"\r\n\0", 3}) != TextView::npos;
}

/// Does a header value hold a control character other than a tab
/// (0x00-0x08, 0x0A-0x1F, 0x7F)? CR, LF and NUL among them
bool tunnelHasControl(TextView value) noexcept {
    for (unsigned char c : value)
        if ((c < 0x20 && c != '\t') || c == 0x7f) return true;
    return false;
}

/// Every header the caller gave is one it may send: a well-formed name, a
/// value that is not empty (libcurl reads "Name:" as "drop your own Name")
/// and holds no control character but a tab, and none of the reserved names
Error tunnelCheckHeaders(const HttpHeaders &headers) noexcept {
    for (const auto &[name, value] : headers) {
        if (!tunnelIsToken(name))
            return APERR(Ec::InvalidParam, "A header name is not a token");
        if (tunnelHasControl(value))
            return APERR(Ec::InvalidParam, "The value of header", name,
                         "holds a control character");
        if (value.find_first_not_of(" \t") == Text::npos)
            return APERR(Ec::InvalidParam, "The value of header", name,
                         "is empty");
        auto lower = tunnelLower(name);
        bool reserved = lower.starts_with(TunnelReservedPrefix) ||
                        lower == TunnelReservedEngine;
        for (auto entry : TunnelReservedHeaders)
            if (lower == entry) reserved = true;
        if (reserved)
            return APERR(Ec::InvalidParam,
                         "A request through the CONNECT tunnel may not set "
                         "header",
                         name);
    }
    return {};
}

/// The label and the token go into the CONNECT's header lines: neither may
/// be empty nor break a line. The error names neither
Error tunnelCheckCredential(const NodeCredential &credential) noexcept {
    if (!credential.label || !credential.token)
        return APERR(Ec::InvalidParam,
                     "This node has no egress credential to open a CONNECT "
                     "tunnel with");
    if (tunnelHasBreak(credential.label) || tunnelHasBreak(credential.token))
        return APERR(Ec::InvalidParam,
                     "This node's egress label or token holds a line break "
                     "or a NUL");
    return {};
}

/// libcurl's process-wide setup, once
void tunnelInitCurl() noexcept {
    static std::once_flag once;
    std::call_once(once, [] { curl_global_init(CURL_GLOBAL_DEFAULT); });
}

/// Frees an easy handle
struct TunnelEasyFree {
    void operator()(CURL *easy) const noexcept { curl_easy_cleanup(easy); }
};

/// Frees a header list
struct TunnelListFree {
    void operator()(curl_slist *list) const noexcept {
        curl_slist_free_all(list);
    }
};

/// Frees a parsed URL
struct TunnelUrlFree {
    void operator()(CURLU *url) const noexcept { curl_url_cleanup(url); }
};

using TunnelList = std::unique_ptr<curl_slist, TunnelListFree>;

/// Appends one "Name: value" line to a header list
bool tunnelAppend(TunnelList &list, TextView line) noexcept {
    Text copy{line};
    auto grown = curl_slist_append(list.get(), copy.c_str());
    if (!grown) return false;
    (void)list.release();
    list.reset(grown);
    return true;
}

/// Is a host, as libcurl parsed it, this machine: localhost, an IPv4
/// literal in 127.0.0.0/8, or [::1]? libcurl normalises IPv4 literals
/// (2130706433, 0x7f.1) to dotted decimal, so dotted decimal is all to read
bool tunnelIsLoopback(TextView host) noexcept {
    const auto lower = tunnelLower(host);
    if (lower == "localhost" || lower == "[::1]") return true;

    // Four decimal octets, the first 127
    int octets = 0;
    size_t at = 0;
    while (at <= lower.size()) {
        auto end = lower.find('.', at);
        if (end == Text::npos) end = lower.size();
        auto octet = lower.substr(at, end - at);
        if (octet.empty() || octet.size() > 3 ||
            octet.find_first_not_of("0123456789") != Text::npos ||
            std::stoi(octet) > 255)
            return false;
        if (octets == 0 && octet != "127") return false;
        ++octets;
        at = end + 1;
    }
    return octets == 4;
}

//-------------------------------------------------------------------------
/// @details
///		A URL as checked: libcurl is handed this very parse (CURLOPT_CURLU)
///		and this one scheme (CURLOPT_PROTOCOLS_STR), so what it connects to
///		cannot differ from what was checked
//-------------------------------------------------------------------------
struct TunnelTarget {
    std::unique_ptr<CURLU, TunnelUrlFree> url;

    /// "https", or "http" for a loopback host only
    Text scheme;

    /// The host, the only part an error may name: the path and query can
    /// be the secret itself
    Text host;
};

/// Parses and checks the URL to reach: https, or http to a loopback host
/// only (the stand-in tests); no userinfo. Refused before any CONNECT
Error tunnelTarget(TextView url, TunnelTarget &target) noexcept {
    target.url.reset(curl_url());
    if (!target.url) return APERR(Ec::OutOfMemory, "Cannot parse a URL");
    Text copy{url};
    if (curl_url_set(target.url.get(), CURLUPART_URL, copy.c_str(), 0) !=
        CURLUE_OK)
        return APERR(Ec::InvalidUrl,
                     "The URL to reach through the CONNECT tunnel does not "
                     "parse");

    char *scheme = nullptr;
    char *host = nullptr;
    if (curl_url_get(target.url.get(), CURLUPART_SCHEME, &scheme, 0) !=
            CURLUE_OK ||
        curl_url_get(target.url.get(), CURLUPART_HOST, &host, 0) !=
            CURLUE_OK) {
        curl_free(scheme);
        curl_free(host);
        return APERR(Ec::InvalidUrl,
                     "The URL to reach through the CONNECT tunnel names no "
                     "host");
    }
    target.scheme = tunnelLower(scheme);
    target.host = host;
    curl_free(scheme);
    curl_free(host);

    // A pre-authenticated download or upload never goes in the clear: https,
    // and http to this machine only
    if (target.scheme != "https" &&
        !(target.scheme == "http" && tunnelIsLoopback(target.host)))
        return APERR(Ec::InvalidUrl,
                     "A URL through the CONNECT tunnel must be https (http "
                     "only to a loopback host):",
                     target.host);

    // No userinfo: libcurl would send it to the destination as
    // Authorization: Basic, and the URL's own secret is all it may carry
    for (auto part : {CURLUPART_USER, CURLUPART_PASSWORD, CURLUPART_OPTIONS}) {
        char *value = nullptr;
        auto found = curl_url_get(target.url.get(), part, &value, 0);
        curl_free(value);
        if (found == CURLUE_OK)
            return APERR(Ec::InvalidUrl,
                         "A URL through the CONNECT tunnel may carry no user, "
                         "password or login options:",
                         target.host);
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		One transfer's state, shared with libcurl's callbacks
//-------------------------------------------------------------------------
struct TunnelTransfer {
    /// The handle, so a callback can read the status
    CURL *easy = nullptr;

    /// Where a 2xx body goes; none keeps it in the response
    const ConnectSink *sink = nullptr;

    /// What the sink returned when it stopped the transfer
    Error sinkError;

    /// The body a PUT sends, and how much of it has gone
    InputData upload;
    size_t sent = 0;

    /// What the destination answered
    ConnectResponse response;
};

/// Each piece of the body: a 2xx one to the sink when there is one, any
/// other kept in the response up to MaxConnectBody, where the transfer
/// stops (marked truncated) rather than draining the rest
size_t tunnelOnWrite(char *data, size_t size, size_t count,
                     void *user) noexcept {
    auto &transfer = *static_cast<TunnelTransfer *>(user);
    const auto length = size * count;

    long status = 0;
    curl_easy_getinfo(transfer.easy, CURLINFO_RESPONSE_CODE, &status);
    if (transfer.sink && status >= 200 && status < 300) {
        if (auto ccode = (*transfer.sink)(
                InputData{_reCast<const uint8_t *>(data), length})) {
            transfer.sinkError = _mv(ccode);
            return 0;
        }
        return length;
    }

    auto &body = transfer.response.body;
    const auto room = MaxConnectBody - body.size();
    if (length > room) {
        body.append(TextView{data, room});
        transfer.response.truncated = true;
        return 0;
    }
    body.append(TextView{data, length});
    return length;
}

/// Each response header line; a status line starts a new set, so an
/// interim response (100 Continue) leaves nothing behind
size_t tunnelOnHeader(char *data, size_t size, size_t count,
                      void *user) noexcept {
    auto &transfer = *static_cast<TunnelTransfer *>(user);
    const auto length = size * count;

    TextView line{data, length};
    while (!line.empty() && (line.back() == '\r' || line.back() == '\n'))
        line.remove_suffix(1);
    if (line.starts_with("HTTP/")) {
        transfer.response.headers.clear();
        return length;
    }

    auto colon = line.find(':');
    if (colon == TextView::npos) return length;
    auto value = line.substr(colon + 1);
    while (!value.empty() && (value.front() == ' ' || value.front() == '\t'))
        value.remove_prefix(1);
    while (!value.empty() && (value.back() == ' ' || value.back() == '\t'))
        value.remove_suffix(1);
    transfer.response.headers[tunnelLower(line.substr(0, colon))] = Text{value};
    return length;
}

/// The next piece of a PUT's body
size_t tunnelOnRead(char *buffer, size_t size, size_t count,
                    void *user) noexcept {
    auto &transfer = *static_cast<TunnelTransfer *>(user);
    const auto left = transfer.upload.size() - transfer.sent;
    const auto length = std::min(size * count, left);
    if (length) {
        std::memcpy(buffer, transfer.upload.data() + transfer.sent, length);
        transfer.sent += length;
    }
    return length;
}

/// Why the proxy refused to open the tunnel, by its status
Text tunnelRefusal(long status) noexcept {
    switch (status) {
        case 407:
            return "the label or the engine's proof is not valid";
        case 403:
            return "the request has no label, the calling engine does not "
                   "hold the label's control, or the destination is not a "
                   "public address";
        case 400:
            return "the proxy did not accept the request";
        default:
            return _ts("the proxy answered ", status);
    }
}

//-------------------------------------------------------------------------
/// @details
///		Sends one request through the CONNECT listener: the label and the
///		engine's token on the CONNECT only, the request itself end to end
///	@param[in]	credential
///		The node's credential: its label and the engine's token
///	@param[in]	url
///		The pre-authenticated URL
///	@param[in]	headers
///		The request's own headers
///	@param[in]	put
///		A PUT of transfer.upload, else a GET
///	@param[in,out]	transfer
///		The transfer's state; its response on success
//-------------------------------------------------------------------------
Error tunnelPerform(const NodeCredential &credential, TextView url,
                    const HttpHeaders &headers, bool put,
                    TunnelTransfer &transfer) noexcept {
    // Step 1: what is sent, checked before anything leaves (the credential
    // already, by connectGet and connectPut)
    if (auto ccode = tunnelCheckHeaders(headers)) return ccode;
    TunnelTarget target;
    if (auto ccode = tunnelTarget(url, target)) return ccode;
    const auto &host = target.host;

    // Step 2: the CONNECT listener, which is plain HTTP on every runtime
    // (client._open_egress_proxy); TLS runs inside the tunnel
    auto proxy = endpoints();
    if (!proxy)
        return APERR(Ec::InvalidParam,
                     "This node has no egress proxy: the task file named "
                     "none, or one this engine cannot use");
    auto address = proxy->address("connect");
    if (!address)
        return APERR(Ec::InvalidParam,
                     "This engine reaches no CONNECT listener on its proxy");
    const auto proxyUrl = _ts("http://", *address);

    // Step 3: the CONNECT's headers, and the request's own
    TunnelList proxyHeaders;
    if (!tunnelAppend(proxyHeaders,
                      _ts("Proxy-Authorization: Bearer ", credential.label)) ||
        !tunnelAppend(proxyHeaders,
                      _ts(EngineHeader, ": ", credential.token)))
        return APERR(Ec::OutOfMemory, "Cannot build the CONNECT's headers");

    // The binding the tunnel is opened for, current on this thread (R396):
    // the proxy holds the label to it; NoBinding for engine-level work, so
    // the CONNECT always names a binding part (it is hooked)
    if (!tunnelAppend(proxyHeaders, _ts(BindingHeader, ": ", sentBinding())))
        return APERR(Ec::OutOfMemory, "Cannot build the CONNECT's headers");

    TunnelList requestHeaders;
    for (const auto &[name, value] : headers)
        if (!tunnelAppend(requestHeaders, _ts(name, ": ", value)))
            return APERR(Ec::OutOfMemory, "Cannot build the request's headers");
    // No 100-continue round trip before a part's body
    if (!tunnelAppend(requestHeaders, "Expect:"))
        return APERR(Ec::OutOfMemory, "Cannot build the request's headers");

    // Step 4: the handle
    tunnelInitCurl();
    std::unique_ptr<CURL, TunnelEasyFree> easy{curl_easy_init()};
    if (!easy) return APERR(Ec::OutOfMemory, "Cannot start a CONNECT request");
    transfer.easy = easy.get();

    // The very parse tunnelTarget checked, and only the scheme it allowed:
    // the check and libcurl cannot read the URL two ways
    auto *h = easy.get();
    curl_easy_setopt(h, CURLOPT_CURLU, target.url.get());
    curl_easy_setopt(h, CURLOPT_PROTOCOLS_STR, target.scheme.c_str());
    curl_easy_setopt(h, CURLOPT_FOLLOWLOCATION, 0L);
    curl_easy_setopt(h, CURLOPT_NOSIGNAL, 1L);

    // Always this tunnel: the explicit proxy wins over HTTPS_PROXY and
    // HTTP_PROXY, an empty no-proxy list over NO_PROXY, and an http URL is
    // tunnelled too, never forwarded with the proxy's headers in it
    curl_easy_setopt(h, CURLOPT_PROXY, proxyUrl.c_str());
    curl_easy_setopt(h, CURLOPT_PROXYTYPE, (long)CURLPROXY_HTTP);
    curl_easy_setopt(h, CURLOPT_NOPROXY, "");
    curl_easy_setopt(h, CURLOPT_HTTPPROXYTUNNEL, 1L);
    curl_easy_setopt(h, CURLOPT_SUPPRESS_CONNECT_HEADERS, 1L);

    // The label and the token on the CONNECT, and only there
    curl_easy_setopt(h, CURLOPT_HEADEROPT, (long)CURLHEADER_SEPARATE);
    curl_easy_setopt(h, CURLOPT_PROXYHEADER, proxyHeaders.get());
    curl_easy_setopt(h, CURLOPT_HTTPHEADER, requestHeaders.get());

    // TLS to the destination against the system's roots (Windows' store;
    // the engine's cacert.pem on *nix), as the shared context Python uses
#if ROCKETRIDE_PLAT_WIN
    curl_easy_setopt(h, CURLOPT_SSL_OPTIONS, (long)CURLSSLOPT_REVOKE_BEST_EFFORT);
#else
    const auto cacertPath = crypto::commonCertPath();
    const auto cacert = cacertPath.gen();
    if (file::exists(cacertPath))
        curl_easy_setopt(h, CURLOPT_CAINFO, cacert.c_str());
#endif
    curl_easy_setopt(h, CURLOPT_SSL_VERIFYPEER, 1L);
    curl_easy_setopt(h, CURLOPT_SSL_VERIFYHOST, 2L);

    // The proxy's limits
    curl_easy_setopt(h, CURLOPT_CONNECTTIMEOUT, TunnelConnectSeconds);
    curl_easy_setopt(h, CURLOPT_LOW_SPEED_LIMIT, 1L);
    curl_easy_setopt(h, CURLOPT_LOW_SPEED_TIME, TunnelIdleSeconds);

    // The callbacks
    curl_easy_setopt(h, CURLOPT_WRITEFUNCTION, tunnelOnWrite);
    curl_easy_setopt(h, CURLOPT_WRITEDATA, &transfer);
    curl_easy_setopt(h, CURLOPT_HEADERFUNCTION, tunnelOnHeader);
    curl_easy_setopt(h, CURLOPT_HEADERDATA, &transfer);
    if (put) {
        curl_easy_setopt(h, CURLOPT_UPLOAD, 1L);
        curl_easy_setopt(h, CURLOPT_INFILESIZE_LARGE,
                         (curl_off_t)transfer.upload.size());
        curl_easy_setopt(h, CURLOPT_READFUNCTION, tunnelOnRead);
        curl_easy_setopt(h, CURLOPT_READDATA, &transfer);
    } else {
        curl_easy_setopt(h, CURLOPT_HTTPGET, 1L);
    }

    // Step 5: send, and say why it failed by the host alone
    auto code = curl_easy_perform(h);
    if (transfer.sinkError) return _mv(transfer.sinkError);
    // A body stopped at the cap is still the destination's answer: its
    // status and headers, and the first MaxConnectBody bytes
    if (code == CURLE_WRITE_ERROR && transfer.response.truncated) code = CURLE_OK;
    if (code != CURLE_OK) {
        long tunnel = 0;
        curl_easy_getinfo(h, CURLINFO_HTTP_CONNECTCODE, &tunnel);
        if (tunnel && (tunnel < 200 || tunnel >= 300))
            return APERR(Ec::AccessDenied,
                         "The egress proxy refused the tunnel to", host, "-",
                         tunnelRefusal(tunnel), _ts("(HTTP ", tunnel, ")"));
        if (code == CURLE_OPERATION_TIMEDOUT)
            return APERR(Ec::Timeout, "The request to", host,
                         "through the CONNECT tunnel timed out");
        return APERR(Ec::RequestFailed, "The request to", host,
                     "through the CONNECT tunnel failed:",
                     curl_easy_strerror(code));
    }
    curl_easy_getinfo(h, CURLINFO_RESPONSE_CODE, &transfer.response.status);
    return {};
}

}  // namespace

//-------------------------------------------------------------------------
/// @details
///		GET a pre-authenticated URL through the proxy's CONNECT listener
///	@param[in]	credential
///		The node's credential (nodeCredential): its label and token
///	@param[in]	url
///		The pre-authenticated URL
///	@param[in]	sink
///		Where a 2xx body goes, piece by piece
///	@param[in]	headers
///		The request's own headers (a Range, say)
//-------------------------------------------------------------------------
ErrorOr<ConnectResponse> connectGet(const NodeCredential &credential,
                                    TextView url, const ConnectSink &sink,
                                    const HttpHeaders &headers) noexcept {
    if (auto ccode = tunnelCheckCredential(credential)) return ccode;
    if (!sink)
        return APERR(Ec::InvalidParam, "A CONNECT GET needs a sink for its body");
    TunnelTransfer transfer;
    transfer.sink = &sink;
    if (auto ccode = tunnelPerform(credential, url, headers, false, transfer))
        return ccode;
    return _mv(transfer.response);
}

//-------------------------------------------------------------------------
/// @details
///		PUT a body to a pre-authenticated URL through the proxy's CONNECT
///		listener
///	@param[in]	credential
///		The node's credential (nodeCredential): its label and token
///	@param[in]	url
///		The pre-authenticated URL
///	@param[in]	body
///		What is sent, with its length as Content-Length
///	@param[in]	headers
///		The request's own headers (a Content-Range, say)
//-------------------------------------------------------------------------
ErrorOr<ConnectResponse> connectPut(const NodeCredential &credential,
                                    TextView url, InputData body,
                                    const HttpHeaders &headers) noexcept {
    if (auto ccode = tunnelCheckCredential(credential)) return ccode;
    TunnelTransfer transfer;
    transfer.upload = body;
    if (auto ccode = tunnelPerform(credential, url, headers, true, transfer))
        return ccode;
    return _mv(transfer.response);
}

}  // namespace engine::egress
