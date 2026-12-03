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

#include "msservices.hpp"

namespace rocketride::store::filter::msservices {
using namespace utility;
using namespace web::http;
using namespace web::http::client;
using namespace web::http::oauth2::experimental;

// Sets required options in the SSL context from the cpprest SDK
// This is required on Unix systems, as we ship our own ca bundle
inline void MsNode::setupSslOptions() noexcept(false) {
#if ROCKETRIDE_PLAT_UNX
    if (auto caFile = crypto::commonCertPath()) {
        _translate([&, caFile = std::move(caFile)] {
            m_msConfig->m_http_config.set_ssl_context_callback(
                [&, caFile = std::move(caFile)](boost::asio::ssl::context &context) {
                    auto res = _call([&, caFile = std::move(caFile)] {
                        context.use_certificate_chain_file(
                            caFile.plat().c_str());
                        context.load_verify_file(caFile.plat().c_str());
                        context.set_verify_mode(boost::asio::ssl::verify_peer);

                        // Disable weaker context
                        context.set_options(
                            boost::asio::ssl::context::default_workarounds |
                            boost::asio::ssl::context::no_sslv2 |
                            boost::asio::ssl::context::no_sslv3 |
                            boost::asio::ssl::context::no_tlsv1 |
                            boost::asio::ssl::context::no_tlsv1_1 |
                            boost::asio::ssl::context::no_compression);

                        // Allow only strong ciphers
                        return SSL_CTX_set_cipher_list(
                            context.native_handle(),
                            "HIGH:!DSS:!aNULL@STRENGTH");
                    });

                    if (res.check())
                        LOG(Always, "Failed to setup ssl:{} cacert:{}",
                            res.ccode(), caFile);
                    else
                        LOG(Always, "Set ca file path in ssl context", caFile);
                });
        });
    }
#endif
}

/// <summary>
/// update config
/// </summary>
/// <param name="msConfig"></param>
//-----------------------------------------------------------------
/// @details
///		update config
///	@param[in]	msConfig
///		ms config
//------------------------------------------------------------------
void MsNode::updateConfig(std::shared_ptr<MsConfig> msConfig) noexcept {
    m_msConfig = msConfig;
}

//-----------------------------------------------------------------
/// @details
///		request oAuth token from MS: the application's own
///		(client credentials), for its tenant
///	@returns
///		Error
//------------------------------------------------------------------
Error MsNode::requestToken() noexcept {
    // THE CONNECTION IS ASKED FOR AGAIN FIRST, and deliberately before the
    // token lock below: the fetch blocks on the
    // server and takes the GIL, and holding this node's lock across it would
    // make the engine's own Python work wait on a network round trip. Asking
    // again is what picks up a secret rotated between two sign-ins, and the
    // fetch re-checks the tenant, so a connection edited to another tenant
    // between a start and a refresh is refused rather than signed in with.
    //
    // It costs a round trip only when the token has expired, because that is
    // the only time this function signs in at all
    if (m_msConfig->m_expires_at <= std::time(0)) {
        // THE HOOK IS COPIED OUT UNDER THE CONFIG'S LOCK and called from the
        // copy. endEndpoint clears it under that lock, so reading it here
        // unguarded could call a std::function while it is being destroyed -
        // the same race the two Texts beside it had. A copy taken under the
        // lock either predates the clear, and keeps its target alive for the
        // call, or is empty, and nothing is asked
        std::function<Error()> refresh;
        _block() {
            std::lock_guard guard{m_msConfig->m_credentialLock};
            refresh = m_msConfig->m_refresh;
        }
        if (refresh)
            if (auto ccode = refresh()) return ccode;
    }

    // The sign-in and Graph endpoints, both before any secret is sent: a test
    // stand-in that is not loopback refuses the client (msEndpoint)
    auto signIn = msEndpoint("RR_TEST_MS_LOGIN_URL", GRAPH_API_OAUTH_ENDPOINT);
    if (!signIn) return signIn.ccode();
    auto graph = msEndpoint("RR_TEST_MS_GRAPH_URL", GRAPH_API_ENDPOINT);
    if (!graph) return graph.ccode();

    {
        // acquire lock
        std::unique_lock lock{m_tokenLock};
        if (m_msConfig->m_expires_at <= std::time(0)) {
            setupSslOptions();
            // THE APP REGISTRATION IS COPIED OUT UNDER THE CONFIG'S OWN
            // LOCK. One MsConfig is shared by every client of an endpoint
            // (createClient) and each client has its own token lock, so the
            // endpoint's fetch can be writing these Texts while this sign-in
            // reads them. The copy is taken under the lock, and the sign-in
            // and the token's config are built from the copy
            Text tenant;
            Text clientId;
            Text clientSecret;
            _block() {
                std::lock_guard guard{m_msConfig->m_credentialLock};
                if (!m_msConfig->isValid())
                    return APERR(Ec::Empty, "Credentials not found!");
                tenant = m_msConfig->m_connectionTenant;
                clientId = m_msConfig->m_clientId;
                clientSecret = m_msConfig->m_clientSecret;
            }

            // THE APP SIGNS IN AT ITS CONNECTION'S TENANT, the directory its
            // registration belongs to. The tenant is one path segment of the
            // sign-in URL, percent-encoded so that no character of it can
            // reach another path; the host is the constant's
            const Text url = _ts(*signIn, rocketride::string::urlEncode(tenant, true),
                                 "/oauth2/v2.0/token");
            http_client login(U_STRING_T(url));

            // THE BODY IS FORM-ENCODED, every value of it: a secret holding
            // "+", "&", "=" or "%" is sent as the characters it holds, never
            // read by the sign-in as a space, another field or an escape
            Text body = _ts(
                "client_id=", rocketride::string::urlEncode(clientId, true),
                "&client_secret=", rocketride::string::urlEncode(clientSecret, true),
                "&grant_type=",
                rocketride::string::urlEncode("client_credentials", true),
                "&scope=", rocketride::string::urlEncode(".default", true));

            http_headers headers;
            http_response response;
            unsigned short int retries = 0;
            headers.add(U_STRING_T("Content-Type"),
                        U_STRING_T("application/x-www-form-urlencoded"));
            do {
                auto ccode = request<Text>(login, methods::POST, body, headers);
                // A SIGN-IN THAT FAILED IS NOT AN ABSENCE. Ec::NotFound means
                // "the thing is not there", and the scan tests for exactly
                // that code to decide a site simply has no drives
                // (MsSharepointConnector's drive listing) or that an item is
                // gone (stat): a credential failure answered NotFound was
                // read as an empty SharePoint rather than a failure, and the
                // scan then succeeded with nothing. The request never
                // reaching Graph is a failed request
                if (ccode.hasCcode()) {
                    // The sign-in counts its OWN tries: an overload makes one
                    // attempt now, so a sign-in that cannot reach Graph is
                    // retried here rather than failing on the first refused
                    // connection, as it did when the overload retried
                    // underneath it
                    if (++retries > MS_MAX_TOKEN_RETRIES)
                        return APERR(Ec::RequestFailed,
                                     "Credential failed, please check:",
                                     ccode.ccode().message());
                    waitBeforeNextRequest();
                    continue;
                }

                // init the expiry time
                m_msConfig->m_expires_at = std::time(0);

                response = ccode.value();
                if (!(response.status_code() == status_codes::OK)) {
                    // A REFUSAL IS NOT A FAILED ATTEMPT, here as in
                    // requestWithCallBack: the login endpoint read these
                    // credentials and said no - a 400 for a secret it will
                    // not take, a 401, a 403 - and asking four more times a
                    // quarter of a minute apart gets the same answer, with
                    // the task waiting a minute for it. The two 4xx that mean
                    // "ask again" keep every retry (isDefinitiveRefusal says
                    // why), which is what the throttle branch below needs.
                    // The answer is mapped exactly as it is after the last
                    // retry, by the same expression, so a refusal reports
                    // what a refusal reported before
                    if (isDefinitiveRefusal(response.status_code()) ||
                        ++retries > MS_MAX_TOKEN_RETRIES)
                        // The same mapping the object store and azure nodes
                        // use for a refused request: the sign-in's own answer
                        // decides. A tenant that refuses these credentials
                        // (401, 403) is a permission failure the operator can
                        // act on; anything else is a failed request. Never
                        // NotFound, which the scan reads as absence
                        return APERR(
                            response.status_code() ==
                                        status_codes::Unauthorized ||
                                    response.status_code() ==
                                        status_codes::Forbidden
                                ? Ec::NoPermissions
                                : Ec::RequestFailed,
                            "Credential failed, please check, error code: ",
                            response.status_code());

                    // THROTTLED: the service's own Retry-After decides the
                    // wait, here as in requestWithCallBack. The sign-in does
                    // not go through that loop - it counts its own tries - so
                    // moving the throttle rule there left this path waiting a
                    // flat interval and giving up in about two and a half
                    // minutes on a 429 that asked for longer. A tenant under
                    // throttling then could not sign in at all, which is
                    // worse than the long retry it replaced
                    if (response.status_code() == status_codes::TooManyRequests)
                        waitBeforeNextRequestThrottled(response);
                    else
                        waitBeforeNextRequest();
                    continue;
                }
                break;
            } while (true);

            web::json::value value = extract_data<web::json::value>(
                response,
                [](http_response &res) { return res.extract_json(); });

            // The sign-in's answer: an object with the token, its lifetime
            // and its type, each of its own type, checked before it is read
            if (auto ccode = graphObject(value, "the sign-in")) return ccode;
            if (!value.has_string_field(U_STRING_T("access_token")) ||
                !value.has_number_field(U_STRING_T("expires_in")) ||
                !value.has_string_field(U_STRING_T("token_type"))) {
                // An answer of the wrong shape is a malformed sign-in, not an
                // absence: InvalidFormat so the scan cannot read it as an
                // empty SharePoint
                return APERR(Ec::InvalidFormat,
                             "Credential failed, please check");
            }

            // The token's lifetime, a whole number of seconds above 0 (3599.0
            // is 3599): one already over, or one an int cannot hold, is a
            // failed sign-in, before the token is kept
            const int lifetime = graphInteger(value, "expires_in");
            if (lifetime <= 0)
                return APERR(Ec::InvalidFormat,
                             "Credential failed, please check: the sign-in's "
                             "token lifetime is not a number of seconds "
                             "above 0");

            oauth2_token token;
            token.set_access_token(graphText(value, "access_token"));
            token.set_expires_in(lifetime);
            token.set_token_type(graphText(value, "token_type"));

            int64_t expiry = token.expires_in();
            // expire our token 5 minutes before actual expiry, 300 sec = 5 min
            // this is to make sure that we do not fail during a request
            int64_t expiresIn =
                expiry > EARLY_REQUEST ? expiry - EARLY_REQUEST : expiry;
            m_msConfig->m_expires_at += expiresIn;

            oauth2_config m_oauth2_config(
                clientId, clientSecret,
                U_STRING_T("dummy"), U_STRING_T("dummy"), U_STRING_T("dummy"));
            m_oauth2_config.set_token(token);
            m_msConfig->m_http_config.set_oauth2(m_oauth2_config);
        }
        // lock released
    }
    m_api.reset(
        new http_client(U_STRING_T(*graph), m_msConfig->m_http_config));
    return {};
}

//-----------------------------------------------------------------
/// @details
///		make a request with http_request
///	@param[in]	request
///		http_request to be requested
///	@returns
///		http_response
//------------------------------------------------------------------
ErrorOr<const http_response> MsNode::request(
    const http_request &request) noexcept {
    if (!m_api) return APERR(Ec::Failed, "Client not initialized");
    if (m_msConfig->m_expires_at <= std::time(0))
        if (auto ccode = requestToken()) return ccode;

    // pplx::task can fail, for eg network issue.
    // When it fails, it throws an exception, we should catch it and retry again
    try {
        pplx::task<http_response> task = m_api->request(request);
        auto taskComplete = task.wait();
        if (taskComplete != pplx::task_group_status::completed)
            return APERR(Ec::RequestFailed, "Task did not complete, retry");
        return task.get();
    } catch (...) {
        return APERR(Ec::RequestFailed, "Task did not complete, retry");
    }
}

//-----------------------------------------------------------------
/// @details
///		request with a method, this method create a request
///	@param[in]	mtd
///		filePath of the file
///	@param[in]	url
///		id of the path
///	@param[in]	header
///		http header
///	@returns
///		http_response
//------------------------------------------------------------------
ErrorOr<const http_response> MsNode::request(
    const method &mtd, Text url, const http_headers &header) noexcept {
    http_request req(mtd);
    utility::string_t urlMessages = utility::string_t() + U_STRING_T(url);
    req.headers() = header;
    // A URL built from what Graph handed back (an id, a stored delta
    // token) may not parse: cpprest throws, and this is noexcept. Its
    // error never names the URL, which may hold a delta token
    try {
        req.set_request_uri(urlMessages);
    } catch (...) {
        return APERR(Ec::InvalidUrl,
                     "A Microsoft Graph request's URL does not parse");
    }

    // ONE ATTEMPT. The tries, the waits and the throttle are
    // requestWithCallBack's, the one level that knows which status codes this
    // caller accepts; retrying here as well multiplied the two
    return request(req);
}

//-----------------------------------------------------------------
/// @details
///		request with a method, this method create a request
///	@param[in]	mtd
///		filePath of the file
///	@param[in]	url
///		id of the path
///	@param[in]	body
///		body of the request
///	@param[in]	header
///		http header
///	@returns
///		http_response
//------------------------------------------------------------------
template <class T>
ErrorOr<const http_response> MsNode::request(
    const method &mtd, Text url, T &body, const http_headers &header) noexcept {
    http_request req(mtd);
    utility::string_t urlMessages = utility::string_t() + U_STRING_T(url);
    req.headers() = header;
    // A URL built from what Graph handed back (an id, a stored delta
    // token) may not parse: cpprest throws, and this is noexcept. Its
    // error never names the URL, which may hold a delta token
    try {
        req.set_request_uri(urlMessages);
    } catch (...) {
        return APERR(Ec::InvalidUrl,
                     "A Microsoft Graph request's URL does not parse");
    }
    req.set_body(body);

    // One attempt; the tries are requestWithCallBack's
    return request(req);
}

//-----------------------------------------------------------------
/// @details
///		request with a method, this method create a request
///	@param[in]	http_client
///		http_client
///	@param[in]	mtd
///		filePath of the file
///	@param[in]	header
///		http header
///	@returns
///		http_response
//------------------------------------------------------------------
ErrorOr<const http_response> MsNode::request(
    http_client &client, const method &mtd,
    const http_headers &header) noexcept {
    http_request req(mtd);
    req.headers() = header;

    // One attempt; the tries are requestWithCallBack's
    int attempt = 0;
    return requestAndCheck(client, req, attempt);
}
//-----------------------------------------------------------------
/// @details
///		request with a method, this method create a request
///	@param[in]	http_client
///		http_client
///	@param[in]	mtd
///		filePath of the file
///	@param[in]	body
///		body of the request
///	@param[in]	header
///		http header
///	@returns
///		http_response
//------------------------------------------------------------------
template <class T>
ErrorOr<const http_response> MsNode::request(
    http_client &client, const method &mtd, T &body,
    const http_headers &header) noexcept {
    http_request req(mtd);
    req.headers() = header;
    req.set_body(body);

    // One attempt; the tries are requestWithCallBack's
    int attempt = 0;
    return requestAndCheck(client, req, attempt);
}

//-----------------------------------------------------------------
/// @details
///		request with a method, this method create a request
///	@param[in]	http_client
///		http_client
///	@param[in]	mtd
///		filePath of the file
///	@param[in]	header
///		http header
///	@returns
///		http_response
//------------------------------------------------------------------
ErrorOr<const http_response> MsNode::requestWithCallBack(
    RequestCallBack callback, const std::vector<web::http::status_code> &codes,
    const unsigned short int max_retries) noexcept {
    // THE ONE RETRY LEVEL. Each `request` overload used to retry
    // MS_MAX_RETRIES times itself, with a wait between tries, and this loop
    // retried MS_MAX_RETRIES times on top: ten tries of ten, so a lasting
    // failure took about 25 minutes to report with no answer and about 90
    // minutes throttled without a Retry-After, as the node's README stated.
    // The tries are counted HERE now, where the accepted status codes and the
    // throttle rule are known, and an overload makes one attempt
    http_response response;
    unsigned int retries = 0;
    for (;;) {
        auto ccode = callback();

        // No answer at all: a refused connection, a task that did not
        // complete, a URL that does not parse. Its cause rides in the error
        // this loop finally returns, which it did not before
        if (ccode.hasCcode()) {
            const auto failed = ccode.ccode();

            // A FAILURE THE NEXT ATTEMPT CANNOT CHANGE fails the request
            // here, with its own cause: a connection the sign-in refused
            // is refused the same way ten more times, and the waits only
            // decide how long the object takes to fail (isTerminalFailure
            // says which codes those are). The cause is what rides out,
            // because it names what a person has to change
            if (isTerminalFailure(failed))
                return MONERR(warning, failed.code(),
                              "request not retried:", failed.message());

            if (++retries > max_retries)
                return MONERR(warning, Ec::Warning,
                              "request failed after:", retries,
                              "retries, the last:", failed.message());
            waitBeforeNextRequest();
            continue;
        }

        response = ccode.value();
        if (hasStatusCode(codes, response.status_code())) return response;

        // A REFUSAL IS NOT A FAILED ATTEMPT. Graph read this request and
        // said no, and it will say the same thing ten more times, so the
        // waits only decide how long the object takes to fail: eleven
        // attempts and ten 15-second waits, about 2.5 minutes, for a
        // permission the app does not have or an item that is not there.
        // It fails on the first answer now. 408 and 429 are not refusals
        // and keep their retries (isDefinitiveRefusal says why), and an
        // answer this caller ACCEPTS has already returned, above
        if (isDefinitiveRefusal(response.status_code()))
            return MONERR(warning, Ec::Warning, "request refused:",
                          response.status_code(), "- not retried");

        if (++retries > max_retries)
            return MONERR(warning, Ec::Warning, "request failed",
                          response.status_code(), "after:", retries,
                          " retries");

        // THROTTLED: Graph's own Retry-After decides the wait, which is why
        // the throttle is handled at this level now that an overload makes
        // one attempt - a flat wait here would ignore the header the service
        // sent. Every other status waits the fixed time, as before
        if (response.status_code() == status_codes::TooManyRequests)
            waitBeforeNextRequestThrottled(response);
        else
            waitBeforeNextRequest();
    }
}

MsContainer::MsContainer() noexcept : m_syncToken() {}

MsContainer::MsContainer(Text syncToken,
                         std::list<web::json::array> values) noexcept
    : m_syncToken(syncToken), m_values(values) {}

MsContainer::MsContainer(const MsContainer &value) noexcept
    : m_syncToken(value.m_syncToken),
      m_values(value.m_values),
      m_statusCode(value.m_statusCode),
      m_isDelta(value.m_isDelta) {}
MsContainer::MsContainer(MsContainer &&value) noexcept
    : m_syncToken(std::move(value.m_syncToken)),
      m_values(std::move(value.m_values)),
      m_statusCode(std::move(value.m_statusCode)),
      m_isDelta(std::move(value.m_isDelta)) {}

MsContainer &MsContainer::operator=(const MsContainer &value) noexcept {
    m_syncToken = value.m_syncToken;
    m_values = value.m_values;
    m_statusCode = value.m_statusCode;
    m_isDelta = value.m_isDelta;
    return *this;
}
MsContainer::~MsContainer() noexcept {}

//-----------------------------------------------------------------
/// @details
///		get sync token
///	@returns
///		returns syncToken
//------------------------------------------------------------------
const Text &MsContainer::syncToken() const noexcept { return m_syncToken; }

std::list<web::json::array> MsContainer::getValues() const noexcept {
    return m_values;
}

void MsContainer::setSyncToken(const Text &syncToken) noexcept {
    m_syncToken = syncToken;
}

void MsContainer::pushValues(web::json::array values) noexcept {
    m_values.push_back(values);
}

void MsContainer::insertList(std::list<web::json::array> &values) noexcept {
    m_values.splice(m_values.end(), values);
}

const web::http::status_code &MsContainer::getStatusCode() const noexcept {
    return m_statusCode;
}
void MsContainer::setStatusCode(
    const web::http::status_code statusCode) noexcept {
    m_statusCode = statusCode;
}

void MsContainer::setIsDelta(const bool isDelta) noexcept {
    m_isDelta = isDelta;
}

void MsContainer::cleanValues() noexcept { m_values.clear(); }

bool MsContainer::isDelta() const noexcept { return m_isDelta; }

ErrorOr<const http_response> MsNode::requestAndCheck(
    http_client &client, const http_request &request, int &retries) noexcept {
    http_response response;

    // pplx::task can fail, for eg network issue.
    // When it fails, it thorws an exception, we should catch it and retry again
    try {
        pplx::task<http_response> task = client.request(request);
        auto taskComplete = task.wait();
        if (taskComplete != pplx::task_group_status::completed) {
            ++retries;
            return APERR(Ec::RequestFailed, "Task did not complete, retry");
        }
        response = task.get();
    } catch (...) {
        ++retries;
        return APERR(Ec::RequestFailed, "Task did not complete, retry");
    }
    return response;
}

//-----------------------------------------------------------------
/// @details
///		A client on a next page's link. The link is requested with the
///		access token, so it is followed only on the origin of this node's
///		own Graph client - the Graph endpoint, or its loopback stand-in in
///		a test (msEndpoint) - and refused on any other scheme, host or
///		port. The base is copied: a sign-in replaces the client
///	@param[in]	link
///		The @odata.nextLink as Graph wrote it
///	@returns
///		The client, or the refusal naming the link's origin
//------------------------------------------------------------------
ErrorOr<std::shared_ptr<http_client>> MsNode::nextPageClient(
    const utility::string_t &link) noexcept {
    if (!m_api) return APERR(Ec::Failed, "Client not initialized");
    const web::uri graph = m_api->base_uri();
    return graphClient(link, "a next page's link", getHttpConfig(), &graph);
}

//-----------------------------------------------------------------
/// @details
///		A listing's error when a page after its first failed:
///		Ec::ShortRead with its cause, so the scan reports it rather than
///		succeed with the pages before it
///	@param[in]	ccode
///		The page's error
//------------------------------------------------------------------
static Error listingCutShort(const Error &ccode) noexcept {
    return APERR(Ec::ShortRead,
                 "A Microsoft Graph listing stopped part way: a page after "
                 "the first failed:",
                 ccode.message());
}

//-----------------------------------------------------------------
/// @details
///		A request's URL as an error may name it: the value of each
///		token= parameter (token, deltatoken, $deltatoken, $skiptoken) is
///		replaced, since a delta token is the listing's state and a
///		message is logged
///	@param[in]	url
///		The URL, absolute or relative
//------------------------------------------------------------------
static Text redactedUrl(TextView url) noexcept {
    Text redacted;
    size_t at = 0;
    while (at < url.size()) {
        const auto token = url.find("token=", at);
        if (token == TextView::npos) {
            redacted += url.substr(at);
            break;
        }
        const auto value = token + sizeof("token=") - 1;
        redacted += url.substr(at, value - at);
        redacted += "<redacted>";
        const auto end = url.find('&', value);
        at = end == TextView::npos ? url.size() : end;
    }
    return redacted;
}

//-----------------------------------------------------------------
/// @details
///		A listing's error when its next link names a page it already
///		read, or it runs past MS_MAX_PAGES pages: it would never end, or
///		hand a page's entries out again
//------------------------------------------------------------------
static Error listingNeverEnds() noexcept {
    return APERR(Ec::ShortRead,
                 "A Microsoft Graph listing stopped part way: its next link "
                 "named a page already read, or it ran past",
                 MS_MAX_PAGES, "pages");
}

//------------------------------------------------------------------
/// @details
///		A listing's error when a page names a next link that is not a
///		string: the listing goes on past it, so it cannot end there
///	@param[in]	url
///		The listing's URL, its tokens redacted
//------------------------------------------------------------------
static Error nextLinkMalformed(TextView url) noexcept {
    return APERR(Ec::InvalidJson, "Microsoft Graph's answer to", url,
                 "names a next link that is not a string");
}

//------------------------------------------------------------------
/// @details
///		get values from a http_request and callback with values
///	@param[in]	mtd
///		request method
/// @param[in] callback
///		callback function
/// @param[in] header [optional]
///		request header
/// @param[in] deltaKey [optional]
///		deltaKey for delta values, differs in different MS nodes
///	@returns
///		values
//------------------------------------------------------------------
ErrorOr<MsContainer> MsNode::requestValuesWithCallBack(
    const method &mtd, Text url, const ScanCallBack &callback, bool isDelta,
    const http_headers &header, const Text deltaKey) noexcept {
    MsContainer msContainer;
    msContainer.setIsDelta(isDelta);
    // callback function for request
    const RequestCallBack requestCallBack =
        [this, &mtd, &url, &header]() -> ErrorOr<const http_response> {
        return request(mtd, url, header);
    };

    // make a request and check for codes OK, NOTFOUND or GONE
    auto ccode = requestWithCallBack(
        requestCallBack, CODE_FOR_OK_OR_NOT_FOUND_WITH_DELTA, MS_MAX_RETRIES);

    // Graph's 404 is "not there" (Ec::NotFound); a first page that failed
    // (its retries spent) is the listing's error, which the scan reports:
    // it was an empty success before
    if (ccode.hasCcode())
        return MONERR(warning, Ec::Warning, "A Microsoft Graph listing failed:",
                      ccode.ccode().message());
    if (ccode.value().status_code() == web::http::status_codes::NotFound)
        return MONERR(warning, Ec::NotFound, "Items not found",
                      redactedUrl(url));

    http_response response = ccode.value();

    // Set status code in mscontainer
    msContainer.setStatusCode(response.status_code());
    if (response.status_code() == status_codes::Gone) {
        msContainer.setIsDelta(false);
        return msContainer;
    }

    // Get json data: a listing page, its shape checked before it is read
    web::json::value responseValue = extract_data<web::json::value>(
        response, [](http_response &res) { return res.extract_json(); });

    auto values = graphValues(responseValue, redactedUrl(url));
    if (!values) return values.ccode();
    msContainer.pushValues(*values);
    // callback, then the page is done: left in the container, its entries
    // were handed out again with the next page's. A page the callback
    // refuses (an entry it cannot name, say) is the listing's error, never
    // logged and passed over, and no delta token is kept for it
    if (auto callbackCcode = callback(msContainer)) return callbackCcode;
    msContainer.cleanValues();
    // get next link values: every link followed is kept, so one naming any
    // page already read (not only the page just read) stops the listing.
    // THE FIRST PAGE'S OWN URL IS ONE OF THEM: it was read above, so a next
    // link naming it is a cycle like any other. Seeded here rather than
    // inserted when it is followed, because this page is never followed -
    // without the seed a link back to page 1 passed the check, was fetched,
    // and only its SECOND appearance ended the listing, handing page 1 out
    // twice.
    //
    // Kept by PATH AND QUERY, not by the link as written: this page's URL is
    // relative to the client's base and a next link is absolute, so the two
    // never compared equal and seeding the URL as written did nothing at all.
    // The base is a COPY: a sign-in in the loop below replaces the client,
    // and a reference into the old one would then name freed memory
    const web::uri base = m_api->base_uri();
    std::set<utility::string_t> fetchedLinks{
        graphPageKey(base, U_STRING_T(url))};
    size_t pages = 1;
    while (responseValue.has_string_field(U_STRING_T("@odata.nextLink"))) {
        // A next link naming a page already read, or a listing past
        // MS_MAX_PAGES pages, would never end or hand a page out again
        const auto nextLink = graphText(responseValue, "@odata.nextLink");
        if (!fetchedLinks.insert(graphPageKey(base, nextLink)).second
            || ++pages > MS_MAX_PAGES)
            return listingNeverEnds();

        // check if config has expired: a sign-in that fails here stops the
        // listing part way, an error, never the pages before it as success
        if (m_msConfig->m_expires_at <= std::time(0))
            if (auto ccode = requestToken()) return listingCutShort(ccode);

        // A next link that is not an http(s) URL, or that is not on the
        // Graph origin, stops the listing part way
        auto tempClient = nextPageClient(nextLink);
        if (!tempClient) return listingCutShort(tempClient.ccode());
        const RequestCallBack requestCallBackNextLink =
            [this, &tempClient]() -> ErrorOr<const http_response> {
            return request(**tempClient, methods::GET);
        };

        // make a request and check for codes OK, NOTFOUND, GONE
        auto ccode = requestWithCallBack(requestCallBackNextLink,
                                         CODE_FOR_OK_OR_NOT_FOUND_WITH_DELTA,
                                         MS_MAX_RETRIES);

        // A page after the first that fails, or that Graph no longer has,
        // stops the listing as an error: a scan that reached part of its
        // listing never reports success
        if (ccode.hasCcode()) return listingCutShort(ccode.ccode());
        if (ccode.value().status_code() == web::http::status_codes::NotFound)
            return APERR(Ec::ShortRead,
                         "A Microsoft Graph listing stopped part way: its "
                         "next page was not found (HTTP 404)");
        // Graph no longer holds the listing's cursor (410): the listing is
        // started again without its token, as for a first page's 410 (the
        // caller asks again from the start); it was retried 10 times, 15 s
        // apart, then failed
        if (ccode.value().status_code() == status_codes::Gone) {
            msContainer.setStatusCode(status_codes::Gone);
            msContainer.setIsDelta(false);
            return msContainer;
        }
        http_response responseNextLink = ccode.value();

        responseValue = extract_data<web::json::value>(
            responseNextLink,
            [](http_response &res) { return res.extract_json(); });

        auto nextLinkValues = graphValues(responseValue, redactedUrl(url));
        if (!nextLinkValues) return listingCutShort(nextLinkValues.ccode());
        msContainer.pushValues(*nextLinkValues);

        // callback: a page it refuses stops the listing part way, and no
        // delta token is kept (it was, on the last page, before)
        if (auto callbackCcode = callback(msContainer))
            return listingCutShort(callbackCcode);
        msContainer.cleanValues();
    }
    if (graphNextLinkMalformed(responseValue))
        return listingCutShort(nextLinkMalformed(redactedUrl(url)));
    if (responseValue.has_string_field(U_STRING_T("@odata.deltaLink"))) {
        Text deltaLink(graphText(responseValue, "@odata.deltaLink"));
        auto test = deltaLink.slice(deltaKey);
        msContainer.setSyncToken(Text(test.second));
    }
    return msContainer;
}

//------------------------------------------------------------------
/// @details
///		get values from a http_request
///	@param[in]	req
///		http_request
///	@returns
///		values
//------------------------------------------------------------------
ErrorOr<MsContainer> MsNode::requestValues(
    const method &mtd, Text url, const http_headers &header,
    const std::vector<web::http::status_code> &codes,
    const Text deltaKey) noexcept {
    MsContainer msContainer;
    const RequestCallBack requestCallBack =
        [this, &mtd, &url, &header]() -> ErrorOr<const http_response> {
        return request(mtd, url, header);
    };

    // The caller's accepted statuses, not a fixed pair: a status this caller
    // MEANS something by has to arrive here, rather than be retried as a
    // failure with the status lost on the way
    auto ccode = requestWithCallBack(requestCallBack, codes, MS_MAX_RETRIES);
    if (ccode.hasCcode())
        return MONERR(warning, Ec::Warning, "Items not found",
                      redactedUrl(url));

    http_response response = ccode.value();
    msContainer.setStatusCode(response.status_code());

    // ONLY A 200 CARRIES A LISTING. Any other status the caller ACCEPTED is
    // an answer ABOUT the resource, not a page of it, so it goes back as a
    // status and nothing is decoded: 410 as before, and a 404 that a caller
    // means something by.
    //
    // Testing for 410 alone was not enough once a caller could accept more.
    // An accepted 404 fell through to graphValues, which requires a `value`
    // array and answered InvalidJson for an error body - so the status the
    // caller accepted it FOR was replaced by a decode failure before the
    // caller's own check for it could run. The listing's shape is still
    // checked for a 200, which is the only status that has a shape
    if (response.status_code() != status_codes::OK) {
        return msContainer;
    }
    // A listing page, its shape checked before it is read
    web::json::value responseValue = extract_data<web::json::value>(
        response, [](http_response &res) { return res.extract_json(); });

    auto values = graphValues(responseValue, redactedUrl(url));
    if (!values) return values.ccode();
    msContainer.pushValues(*values);
    // Every link followed is kept: one naming any page already read stops
    // the listing. Seeded with THIS page, which nothing follows and which a
    // next link can therefore name without being caught, and keyed by path
    // and query because this page's URL is relative while a next link is
    // absolute. A copy, since a sign-in in the loop replaces the client
    const web::uri base = m_api->base_uri();
    std::set<utility::string_t> fetchedLinks{
        graphPageKey(base, U_STRING_T(url))};
    size_t pages = 1;
    while (responseValue.has_string_field(U_STRING_T("@odata.nextLink"))) {
        // A next link naming a page already read, or a listing past
        // MS_MAX_PAGES pages, would never end or list a page again
        const auto nextLink = graphText(responseValue, "@odata.nextLink");
        if (!fetchedLinks.insert(graphPageKey(base, nextLink)).second
            || ++pages > MS_MAX_PAGES)
            return listingNeverEnds();

        // check if config has expired: a sign-in that fails here stops the
        // listing part way, an error, never the pages before it as success
        if (m_msConfig->m_expires_at <= std::time(0))
            if (auto ccode = requestToken()) return listingCutShort(ccode);

        // A next link that is not an http(s) URL, or that is not on the
        // Graph origin, stops the listing part way
        auto tempClient = nextPageClient(nextLink);
        if (!tempClient) return listingCutShort(tempClient.ccode());
        const RequestCallBack requestCallBackNextLink =
            [this, &tempClient]() -> ErrorOr<const http_response> {
            return request(**tempClient, methods::GET);
        };

        auto ccode = requestWithCallBack(requestCallBackNextLink, CODE_FOR_OK,
                                         MS_MAX_RETRIES);
        // A page after the first that fails is the listing's error, never a
        // short list
        if (ccode.hasCcode()) return listingCutShort(ccode.ccode());
        http_response responseNextLink = ccode.value();

        responseValue = extract_data<web::json::value>(
            responseNextLink,
            [](http_response &res) { return res.extract_json(); });

        auto nextLinkValues = graphValues(responseValue, redactedUrl(url));
        if (!nextLinkValues) return listingCutShort(nextLinkValues.ccode());
        msContainer.pushValues(*nextLinkValues);
    }
    // A next link of another type: never a short list taken as complete
    if (graphNextLinkMalformed(responseValue))
        return listingCutShort(nextLinkMalformed(redactedUrl(url)));
    if (responseValue.has_string_field(U_STRING_T("@odata.deltaLink"))) {
        Text deltaLink(graphText(responseValue, "@odata.deltaLink"));
        auto test = deltaLink.slice(deltaKey);
        msContainer.setSyncToken(Text(test.second));
    }
    return msContainer;
}

//-----------------------------------------------------------------
/// @details
///		get a value from http_request
///	@param[in]	req
///		http_request
///	@returns
///		value
//------------------------------------------------------------------
ErrorOr<MsContainer> MsNode::requestValue(const method &, Text url,
                                          const http_headers &header) noexcept {
    MsContainer msContainer;
    http_response response;

    const RequestCallBack requestCallBack =
        [this, &url, &header]() -> ErrorOr<const http_response> {
        return request(methods::GET, url, header);
    };

    auto ccode = requestWithCallBack(requestCallBack, CODE_FOR_OK_OR_NOT_FOUND,
                                     MS_MAX_RETRIES);
    if (ccode.hasCcode()) return MONERR(warning, Ec::Warning, "Item not found");
    response = ccode.value();

    msContainer.setStatusCode(response.status_code());

    if (response.status_code() != status_codes::OK) {
        return APERR(Ec::Failed,
                     "Request failed with error code:", response.status_code());
    }

    web::json::value responseValue = extract_data<web::json::value>(
        response, [](http_response &res) { return res.extract_json(); });
    if (auto ccode = graphObject(responseValue, redactedUrl(url))) return ccode;

    // create array of 1, MsContainer works with array
    web::json::value values = web::json::value::array(1);
    // add response value to array
    values[0] = responseValue;
    msContainer.pushValues(values.as_array());
    return msContainer;
}

//-----------------------------------------------------------------
/// @details
///		API throttled, wait for seconds
///	@param[in]	response
///		http_response
//------------------------------------------------------------------
void MsNode::waitBeforeNextRequestThrottled(http_response &response) noexcept {
    // default 60 seconds
    string_t waitInSec(U_STRING_T(std::to_string(DEFAULT_THROTTLE_WAIT)));

    // Get the Retry-After from the response
    // response header contains Retry-After
    if (response.headers().has(U_STRING_T("Retry-After")))
        waitInSec = response.headers()[U_STRING_T("Retry-After")];

    MONERR(warning, Ec::Warning,
           "Request to Graph API is throttled, waiting for", waitInSec,
           " seconds");

    try {
        int value = std::stoi(waitInSec.c_str());
        async::sleep(time::seconds(value));
    } catch (...) {
        // stoi failed, sleep for 60 seconds
        async::sleep(time::seconds(DEFAULT_THROTTLE_WAIT));
    }
}

}  // namespace rocketride::store::filter::msservices
