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

#define U_STRING_T(x) utility::conversions::to_string_t(x)

//-----------------------------------------------------------------------------
//
//	Defines the interface for the Graph Api endpoint
//
//-----------------------------------------------------------------------------

namespace rocketride::store::filter::msservices {
using namespace utility;
using namespace web::http;
using namespace web::http::client;
class MsContainer;

using SetSyncTokenCallBack = std::function<Error(TextView, TextView)>;
using GetSyncTokenCallBack = std::function<ErrorOr<Text>(TextView)>;
using RequestCallBack = std::function<ErrorOr<const http_response>()>;

using ScanCallBack = std::function<Error(MsContainer &)>;

static const unsigned short int MS_MAX_RETRIES = 10;

// The most pages a listing follows: a next link that never ends (one naming
// the page just read, say) stops there, an error, never a loop
static const size_t MS_MAX_PAGES = 10000;

// token max retries
static const unsigned short int MS_MAX_TOKEN_RETRIES = 4;

// Graph Api endpoint
static const Text GRAPH_API_ENDPOINT = "https://graph.microsoft.com/v1.0/";

// Graph Api oAuth endpoint
static const Text GRAPH_API_OAUTH_ENDPOINT =
    "https://login.microsoftonline.com/";

//-------------------------------------------------------------------------
/// @details
///		Whether a stand-in URL is exactly a loopback origin and a path:
///		http://127.0.0.1:<port>/... or http://[::1]:<port>/..., nothing
///		between the port and the first "/" (no userinfo, no other host).
///		"localhost" is not taken: a hosts file can point it anywhere
//-------------------------------------------------------------------------
inline bool isLoopbackStandIn(TextView url) noexcept {
    for (TextView prefix : {"http://127.0.0.1:"_tv, "http://[::1]:"_tv}) {
        if (!url.starts_with(prefix)) continue;
        auto rest = url.substr(prefix.size());
        size_t digits = 0;
        while (digits < rest.size() && rest[digits] >= '0' &&
               rest[digits] <= '9')
            ++digits;
        return digits > 0 && digits <= 5 && digits < rest.size() &&
               rest[digits] == '/' && url.ends_with("/");
    }
    return false;
}

//-------------------------------------------------------------------------
/// @details
///		The Graph or sign-in endpoint the node uses: the constant, unless
///		the engine PROCESS's own environment names a stand-in for engine_tests
///		(RR_TEST_MS_GRAPH_URL, RR_TEST_MS_LOGIN_URL). A test seam only, and
///		it redirects where a client secret is sent, so it cannot reach
///		production:
///		- it is read from the process environment only, never from a pipe,
///		  a config or a control's env (which the server writes into the task
///		  file, never into a process's environment);
///		- the server never passes it to an engine it starts: an engine's
///		  environment is the server's filtered by an allowlist
///		  (task_engine.filter_subprocess_env), which takes no RR_TEST_ name;
///		- a value that is not exactly a loopback origin is REFUSED, so the
///		  node starts no client, rather than ignored
///	@param[in]	variable
///		The environment variable
///	@param[in]	endpoint
///		The real endpoint
///	@returns
///		The endpoint to use, or the refusal of a stand-in that is not loopback
//-------------------------------------------------------------------------
inline ErrorOr<Text> msEndpoint(const char *variable,
                                const Text &endpoint) noexcept {
    const auto *standIn = std::getenv(variable);
    if (!standIn || !*standIn) return endpoint;
    if (!isLoopbackStandIn(standIn))
        return APERR(Ec::InvalidParam, variable,
                     "names a stand-in that is not a loopback address "
                     "(http://127.0.0.1:<port>/ or http://[::1]:<port>/): "
                     "refused, it is a test seam only");
    return Text{standIn};
}

// 5 mins in seconds
static const int64_t EARLY_REQUEST = 300;

// Default wait before next request
static const int8_t DEFAULT_WAIT = 15;

// Default wait before next throttle request
static const int8_t DEFAULT_THROTTLE_WAIT = 60;

// delta key
static const Text DELTA_KEY = "deltatoken=";

inline static web::json::value &getValue(web::json::value &value,
                                         Text key) noexcept {
    return value[U_STRING_T(key)];
}

inline static bool hasField(const web::json::value &value, Text key) noexcept {
    return value.has_field(U_STRING_T(key));
}

inline static bool hasField(const web::json::object &object,
                            Text key) noexcept {
    return object.find(U_STRING_T(key)) != object.end();
}

//-----------------------------------------------------------------------------
// Checked reads of a Graph answer. Every caller is noexcept, and cpprest's
// as_array, as_object, as_string and as_integer throw on a value of another
// shape (a null body from an answer that did not parse, a non-JSON body, a
// member of another type), which would end the engine. So the shape is
// checked before anything is read: a body that is not what Graph sends fails
// its request with a clear error; a member of another type reads as empty
//-----------------------------------------------------------------------------

/// Whether a Graph answer's body is a JSON object; an error naming the
/// request when it is not
inline static Error graphObject(const web::json::value &body,
                                TextView what) noexcept {
    if (body.is_object()) return {};
    return APERR(Ec::InvalidJson, "Microsoft Graph's answer to", what,
                 "is not a JSON object");
}

/// A Graph listing's page: an object whose "value" is an array of objects
inline static ErrorOr<web::json::array> graphValues(
    const web::json::value &body, TextView what) noexcept {
    if (auto ccode = graphObject(body, what)) return ccode;
    if (!body.has_array_field(U_STRING_T("value")))
        return APERR(Ec::InvalidJson, "Microsoft Graph's answer to", what,
                     "holds no \"value\" array");
    const auto &values = body.at(U_STRING_T("value")).as_array();
    for (const auto &value : values)
        if (!value.is_object())
            return APERR(Ec::InvalidJson, "Microsoft Graph's answer to", what,
                         "lists an entry that is not a JSON object");
    return values;
}

/// A string member, or empty when the value is not an object or the member
/// is missing or not a string
inline static utility::string_t graphText(const web::json::value &object,
                                          const Text &key) noexcept {
    if (!object.has_string_field(U_STRING_T(key))) return {};
    return object.at(U_STRING_T(key)).as_string();
}

/// An integer member, or 0 when it is missing, not a number, or past an
/// int's range (never truncated): one written with a fraction (3599.0) is
/// taken whole, never read as 0; one with a fraction below 0 reads as 0
inline static int graphInteger(const web::json::value &object,
                               const Text &key) noexcept {
    if (!object.has_number_field(U_STRING_T(key))) return 0;
    const auto &number = object.at(U_STRING_T(key));
    if (number.is_integer()) {
        const auto &whole = number.as_number();
        return whole.is_int32() ? whole.to_int32() : 0;
    }
    const double value = number.as_double();
    if (!(value >= 0 && value <= (double)std::numeric_limits<int>::max()))
        return 0;
    return (int)value;
}

/// Whether a Graph listing's page names a next link that is not a string: the
/// listing goes on past that page, so it must not end there as if complete
/// (only a page naming no next link is the last)
inline static bool graphNextLinkMalformed(
    const web::json::value &page) noexcept {
    return page.has_field(U_STRING_T("@odata.nextLink")) &&
           !page.has_string_field(U_STRING_T("@odata.nextLink"));
}

/// A part of a URL (its scheme or host) in lower case, for comparing without
/// case
inline static Text graphLower(const utility::string_t &part) noexcept {
    Text lower(part);
    lower.lowerCase();
    return lower;
}

/// The port a URL names, or its scheme's own when it names none: 443 for
/// https, 80 for http
inline static int graphPort(const web::uri &uri) noexcept {
    if (uri.port() > 0) return uri.port();
    const Text scheme = graphLower(uri.scheme());
    if (scheme == "https") return 443;
    if (scheme == "http") return 80;
    return -1;
}

/// A URL's origin, scheme://host:port, for an error: never its user info,
/// path or query, which may carry a credential
inline static Text graphOrigin(const web::uri &uri) noexcept {
    return _ts(graphLower(uri.scheme()), "://", graphLower(uri.host()), ":",
               graphPort(uri));
}

/// Whether two URLs share an origin: the same scheme and host, each compared
/// without case, and the same port
inline static bool graphSameOrigin(const web::uri &one,
                                   const web::uri &other) noexcept {
    return graphLower(one.scheme()) == graphLower(other.scheme()) &&
           graphLower(one.host()) == graphLower(other.host()) &&
           graphPort(one) == graphPort(other);
}

/// A client on a URL Graph handed back (a next page's link, a download or an
/// upload link): an absolute http(s) URL that parses, checked before cpprest
/// is given it, since it throws on one that does not and every caller is
/// noexcept. The error names what the link was, never the link: a download
/// or upload link carries its own credential.
///
/// With an origin, the link must be on it, or no client is built. A next
/// page's link is requested with the access token, so it is held to the
/// Graph origin the node's own requests use: a link on another scheme, host
/// or port is refused, and the error names the link's origin, never its path
/// or query
inline static ErrorOr<std::shared_ptr<http_client>> graphClient(
    const utility::string_t &link, TextView what,
    const http_client_config &config = http_client_config(),
    const web::uri *origin = nullptr) noexcept {
    try {
        if (link.empty() || !web::uri::validate(link))
            return APERR(Ec::InvalidUrl, "Microsoft Graph handed back", what,
                         "that is not a URL");
        web::uri uri(link);
        if ((uri.scheme() != U_STRING_T("https") &&
             uri.scheme() != U_STRING_T("http")) ||
            uri.host().empty())
            return APERR(Ec::InvalidUrl, "Microsoft Graph handed back", what,
                         "that is not an http(s) URL");
        if (origin && !graphSameOrigin(uri, *origin))
            return APERR(Ec::InvalidUrl, "Microsoft Graph handed back", what,
                         "on", graphOrigin(uri), "and not on",
                         graphOrigin(*origin),
                         "- it is not followed, so the access token is not "
                         "sent there");
        return std::make_shared<http_client>(uri, config);
    } catch (...) {
        return APERR(Ec::InvalidUrl, "Microsoft Graph handed back", what,
                     "that is not a URL");
    }
}

/// A listing page's identity for the followed-links set: its path and query,
/// which together name a page.
///
/// The two things compared are not written the same way. A listing's own URL
/// is RELATIVE to the client's base - "sites/<id>/drives/<id>/items/<id>/
/// delta?top=1000&select=..." - because that is what set_request_uri takes,
/// while a next link is the ABSOLUTE URL Graph hands back. Comparing them as
/// strings never matched, so seeding the first page's own URL did nothing and
/// a next link naming page one was followed, handing that page out twice.
///
/// Joining is done the way the client itself joins, base path then request
/// path with one slash between, rather than by URI resolution: a base with
/// no trailing slash resolves "sites/x" against the base's PARENT, which
/// would silently key every page under the wrong path
inline static utility::string_t graphPageKey(
    const web::uri &base, const utility::string_t &link) noexcept {
    try {
        // An ABSOLUTE link (what Graph hands back) is parsed, which is what
        // tells its path from its host
        if (link.find(U_STRING_T("://")) != utility::string_t::npos) {
            const web::uri parsed(link);
            if (parsed.query().empty()) return parsed.path();
            return parsed.path() + U_STRING_T("?") + parsed.query();
        }

        // A RELATIVE one is split by hand rather than parsed: cpprest's uri
        // is not relied on to accept a relative reference here, and a parse
        // that threw would be caught below and key the page by its relative
        // text - which is exactly the mismatch being fixed, restored
        // silently. Plain character literals, since U_STRING_T converts a
        // STRING
        utility::string_t basePath = base.path();
        if (!basePath.empty() && basePath.back() == '/') basePath.pop_back();

        utility::string_t relative = link;
        if (relative.empty() || relative.front() != '/')
            relative = U_STRING_T("/") + relative;

        // The query rides along as written; it is part of what names a page
        // (a skiptoken lives there)
        return basePath + relative;
    } catch (...) {
        // Unparseable: keyed by what it says. Such a link cannot be followed
        // anyway, since graphClient refuses it, so the set only has to avoid
        // treating two different ones as the same page
        return link;
    }
}

inline static void waitBeforeNextRequest() noexcept {
    async::sleep(time::seconds(DEFAULT_WAIT));
}

// predefined status codes
static const std::vector<web::http::status_code> CODE_FOR_OK = {
    web::http::status_codes::OK};

static const std::vector<web::http::status_code> CODE_FOR_OK_WITH_DELTA = {
    web::http::status_codes::OK, web::http::status_codes::Gone};

static const std::vector<web::http::status_code>
    CODE_FOR_OK_OR_NOT_FOUND_WITH_DELTA = {web::http::status_codes::OK,
                                           web::http::status_codes::NotFound,
                                           web::http::status_codes::Gone};

static const std::vector<web::http::status_code> CODES_FOR_FILE_CREATED = {
    web::http::status_codes::OK, web::http::status_codes::Accepted,
    web::http::status_codes::Created};

static const std::vector<web::http::status_code> CODE_FOR_DELETED = {
    web::http::status_codes::NoContent};

static const std::vector<web::http::status_code> CODE_FOR_OK_OR_NOT_FOUND = {
    web::http::status_codes::OK, web::http::status_codes::NotFound};

inline static bool hasStatusCode(
    const std::vector<web::http::status_code> &codes,
    web::http::status_code code) noexcept {
    auto result = std::find(codes.begin(), codes.end(), code);
    return result != codes.end();
}

//-------------------------------------------------------------------------
/// @details
///		An answer in the 4xx range that asking again cannot change: Graph
///		read the request and refused it. A missing permission (403), a URL
///		it will not take (400), an item that is not there (404), a
///		conflict (409) - the next ten asks get the same answer, so the
///		only thing the retries buy is the time the object takes to fail.
///
///		TWO 4xx DO MEAN "ASK AGAIN" and are not definitive: 408, where the
///		service timed the request out itself, and 429, a throttle, which
///		carries the wait it wants in Retry-After. Those two keep every
///		retry they had.
///
///		An answer the CALLER accepts never reaches this test: the accepted
///		codes are checked first, so a 404 that means "not there" to a
///		delta scan, or a 410 Gone that means "start again", still comes
///		back as the answer it is
///	@param[in]	code
///		The status code Graph answered with
///	@returns
///		true when the request should fail on this answer, unretried
//-------------------------------------------------------------------------
inline static bool isDefinitiveRefusal(web::http::status_code code) noexcept {
    return code >= 400 && code < 500 &&
           code != web::http::status_codes::RequestTimeout &&
           code != web::http::status_codes::TooManyRequests;
}

//-------------------------------------------------------------------------
/// @details
///		THE SAME RULE FOR A FAILURE WITH NO ANSWER IN IT, for the ONE code
///		that can only be a refusal. An attempt can fail before anything is
///		sent, and a refusal among those cannot change by being asked
///		again: a connection minted for another tenant, and a sign-in the
///		tenant answered 401 or 403. Both are Ec::NoPermissions, and asking
///		eleven times buys ten 15-second waits, eleven credential fetches
///		and the same answer.
///
///		WHY NOTHING ELSE IS IN THIS LIST, which a first version of it got
///		wrong. The code has to tell a refusal from a failure that may pass
///		on the next attempt, and only this one does:
///
///		 - Ec::InvalidParam is what the credential fetch returns for EVERY
///		   failure of the engine's channel, a refusal and a timeout alike
///		   (egress.cpp wraps the Python exception). Treating it as terminal
///		   failed a temporary timeout on its first attempt - and that retry
///		   was the only path that asked for the token again.
///		 - Ec::InvalidFormat is a sign-in answer of the wrong shape, which
///		   a proxy's error page can produce as easily as the service can,
///		   so it may well pass on the next attempt.
///		 - Ec::RequestFailed is the transport's own failure code AND the
///		   code a definitive sign-in refusal that is not 401 or 403 carries
///		   (a 400 from the token endpoint), so it cannot say which it is.
///		   That one still costs its retries; telling the two apart needs a
///		   result the sign-in carries out of its own loop, not a code.
///
///		So the list is by code, deliberately one code long, and a code not
///		in it keeps every retry it had
///	@param[in]	failed
///		The error an attempt returned
///	@returns
///		true when the request should fail on it, unretried
//-------------------------------------------------------------------------
inline static bool isTerminalFailure(const Error &failed) noexcept {
    return failed == Ec::NoPermissions;
}

struct MsConfig {
    //-------------------------------------------------------------------------
    /// @details
    ///		The node's own tenant setting: the directory this source reads,
    ///		which keys the endpoint's state (getConfigSubKey). It is never
    ///		where the app signs in: the connection's tenant is, and a
    ///		connection for another tenant is refused
    //-------------------------------------------------------------------------
    Text m_tenantId;

    //-------------------------------------------------------------------------
    /// @details
    ///		The app registration, as the connection holds it: the tenant the
    ///		app belongs to, where it signs in, and its client id and secret
    //-------------------------------------------------------------------------
    Text m_connectionTenant;
    Text m_clientId;
    Text m_clientSecret;
    time_t m_expires_at;

    //-------------------------------------------------------------------------
    /// @details
    ///		GUARDS THE APP REGISTRATION ABOVE, because one MsConfig is SHARED:
    ///		createClient hands every client of an endpoint the same config, and
    ///		each client has its own token lock, so that lock serialises nothing
    ///		between them. The endpoint's fetch from its connection WRITES the
    ///		tenant, client id and secret while another client may be reading
    ///		them to sign in, which is a data race on Text members - a torn read
    ///		at best, a freed buffer at worst.
    ///
    ///		So the fetch assigns under this lock and the sign-in copies out
    ///		under it. The order is always fetch-then-sign-in, never the
    ///		reverse: the refresh hook runs before the token lock is taken, so
    ///		nothing holds this lock while waiting for that one
    //-------------------------------------------------------------------------
    std::mutex m_credentialLock;

    //-------------------------------------------------------------------------
    /// @details
    ///		FETCHES THE CONNECTION AGAIN, set by the endpoint when it is
    ///		configured and emptied when it ends.
    ///
    ///		The sign-in calls it before it takes the token lock, so a secret
    ///		rotated between two sign-ins is picked up, and so that the
    ///		fetch - which blocks on the server and takes the GIL - is never
    ///		made with that lock held. It checks the tenant as the first fetch
    ///		did: a connection edited to another tenant between a start and a
    ///		refresh is refused rather than used
    //-------------------------------------------------------------------------
    std::function<Error()> m_refresh;

    //-------------------------------------------------------------------------
    /// @details
    ///		http client config for the connection
    //-------------------------------------------------------------------------
    http_client_config m_http_config;

    MsConfig() : m_expires_at(std::time(0)), m_http_config() {}

    MsConfig(const MsConfig &) = delete;
    MsConfig(MsConfig &&) = delete;
    MsConfig &operator=(const MsConfig &) = delete;
    MsConfig &operator=(MsConfig &&) = delete;

    //-------------------------------------------------------------------------
    /// @details
    ///		Check if MsConfig is valid.
    ///	@returns
    ///		Boolean
    //-------------------------------------------------------------------------
    bool isValid() {
        // The application signs in as itself, at its connection's tenant,
        // with its client id and secret
        return !m_connectionTenant.empty() && !m_clientId.empty() &&
               !m_clientSecret.empty();
    }
};

class MsContainer {
public:
    MsContainer() noexcept;
    MsContainer(Text, std::list<web::json::array>) noexcept;
    ~MsContainer() noexcept;
    MsContainer(const MsContainer &) noexcept;
    MsContainer(MsContainer &&) noexcept;
    MsContainer &operator=(const MsContainer &v) noexcept;
    const Text &syncToken() const noexcept;
    std::list<web::json::array> getValues() const noexcept;
    void setSyncToken(const Text &syncToken) noexcept;
    void pushValues(web::json::array) noexcept;
    void insertList(std::list<web::json::array> &values) noexcept;

    const web::http::status_code &getStatusCode() const noexcept;
    void setStatusCode(const web::http::status_code) noexcept;
    void setIsDelta(const bool value) noexcept;
    bool isDelta() const noexcept;
    void cleanValues() noexcept;

private:
    //-------------------------------------------------------------------------
    /// @details
    ///		syncToken(delta) for the request
    //-------------------------------------------------------------------------
    Text m_syncToken;

    //-------------------------------------------------------------------------
    /// @details
    ///		status code of the response
    //-------------------------------------------------------------------------
    web::http::status_code m_statusCode{};

    //-------------------------------------------------------------------------
    /// @details
    ///		specifies if the request is delta or full
    //-------------------------------------------------------------------------
    bool m_isDelta{};

    //-------------------------------------------------------------------------
    /// @details
    ///		values from the response
    //-------------------------------------------------------------------------
    std::list<web::json::array> m_values;

public:
    //-------------------------------------------------------------------------
    /// @details
    ///		helper function to convert Graph API Date and time to time_t
    /// @param[in]	dt
    ///		Graph Api format date and time
    ///	@returns
    ///		time_t
    //-------------------------------------------------------------------------
    static time_t convertFromGraphAPIDateTime(
        const utility::datetime &dt) noexcept {
        // best description of the constant:
        // https://stackoverflow.com/questions/6161776/convert-windows-filetime-to-second-in-unix-linux
        constexpr long long _seconds_to_unix_epoch = 11644473600LL;

        static const utility::datetime::interval_type _msTicks =
            static_cast<utility::datetime::interval_type>(10000);
        static const utility::datetime::interval_type _secondTicks =
            1000 * _msTicks;

        const auto seconds = dt.to_interval() / _secondTicks;
        if (seconds >= _seconds_to_unix_epoch) {
            return seconds - _seconds_to_unix_epoch;
        } else {
            return -1;
        }
    }
};

class MsNode {
public:
    MsNode() : m_api(), m_msConfig() {}
    explicit MsNode(std::shared_ptr<MsConfig> msConfig)
        : m_msConfig(msConfig), m_api() {}

    MsNode(const MsNode &) = delete;
    MsNode(MsNode &&) = delete;
    MsNode &operator=(const MsNode &) = delete;
    MsNode &operator=(MsNode &&) = delete;

    virtual ~MsNode() {}

    void updateConfig(std::shared_ptr<MsConfig> msConfig) noexcept;
    Error requestToken() noexcept;

    ErrorOr<const http_response> request(
        const method &, Text url,
        const http_headers &header = http_headers()) noexcept;
    template <class T>
    ErrorOr<const http_response> request(const method &, Text url, T &body,
                                         const http_headers &header) noexcept;
    template <class T>
    ErrorOr<const http_response> request(http_client &client, const method &,
                                         T &body,
                                         const http_headers &header) noexcept;
    ErrorOr<const http_response> request(
        http_client &client, const method &,
        const http_headers &header = http_headers()) noexcept;

    ErrorOr<const http_response> requestWithCallBack(
        RequestCallBack callback,
        const std::vector<web::http::status_code> &codes,
        const unsigned short int max_retries) noexcept;

protected:
    http_client_config getHttpConfig() { return m_msConfig->m_http_config; }

    //-------------------------------------------------------------------------
    /// @details
    ///		A client on a next page's link Graph handed back, carrying the
    ///		access token: only on the origin of this node's own Graph client,
    ///		refused on any other (graphClient)
    ///	@param[in]	link
    ///		The @odata.nextLink as Graph wrote it
    ///	@returns
    ///		The client, or the refusal
    //-------------------------------------------------------------------------
    ErrorOr<std::shared_ptr<http_client>> nextPageClient(
        const utility::string_t &link) noexcept;

    // Template function to extract data from an HTTP response and handle errors
    template <typename T, typename F>
    T extract_data(http_response &response, F extract_fn) noexcept {
        // Extract the data from the response body
        pplx::task<T> task = extract_fn(response);

        try {
            // Wait for the data to become available
            task.wait();

            // Get the data object
            T data = task.get();

            // Return the data object
            return data;
        } catch (...) {
            // Handle the exception
            MONERR(warning, Ec::Warning, "Extract task did not complete");

            // Return an empty object if there was an error
            return T();
        }
    }
    //-------------------------------------------------------------------------
    /// @details
    ///		MsConfig with credentials for the connection
    //-------------------------------------------------------------------------
    std::shared_ptr<MsConfig> m_msConfig;

    /// @param codes
    ///		The statuses this caller ACCEPTS, so they reach it instead of
    ///		being retried as failures. The default is the listing pair, 200
    ///		and 410. A caller that MEANS something by a 404 - a site's drive
    ///		list that simply is not there - must say so here, or the 404 is
    ///		retried to exhaustion and arrives as a plain failure with the
    ///		status lost, and the caller's own check for it never runs
    ErrorOr<MsContainer> requestValues(
        const method &, Text url, const http_headers &header = http_headers(),
        const std::vector<web::http::status_code> &codes =
            CODE_FOR_OK_WITH_DELTA,
        const Text deltaKey = DELTA_KEY) noexcept;
    ErrorOr<MsContainer> requestValuesWithCallBack(
        const method &, Text url, const ScanCallBack &callback,
        bool isDelta = false, const http_headers &header = http_headers(),
        const Text deltaKey = DELTA_KEY) noexcept;
    ErrorOr<MsContainer> requestValue(
        const method &, Text url,
        const http_headers &header = http_headers()) noexcept;

    //-------------------------------------------------------------------------
    /// @details
    ///		WAIT OUT A THROTTLED ANSWER: the service's own `Retry-After` where
    ///		it sent one, the fixed wait where it did not.
    ///
    ///		Protected rather than private because a derived connector runs its
    ///		own retry loop over a request this class does not make for it -
    ///		Sharepoint's part-by-part download - and that loop has to wait the
    ///		same way this class does, not a second way of its own
    ///	@param[in]	response
    ///		The throttled answer, read for its `Retry-After` header
    //-------------------------------------------------------------------------
    void waitBeforeNextRequestThrottled(http_response &response) noexcept;

private:
    //-------------------------------------------------------------------------
    /// @details
    ///		Http client to make connection
    //-------------------------------------------------------------------------
    std::shared_ptr<http_client> m_api;

    ErrorOr<const http_response> request(const http_request &request) noexcept;
    inline void setupSslOptions() noexcept(false);
    ErrorOr<const http_response> requestAndCheck(http_client &client,
                                                 const http_request &request,
                                                 int &retries) noexcept;
    //-----------------------------------------------------------------
    /// @details
    ///     lock to get token
    //-----------------------------------------------------------------
    std::mutex m_tokenLock;
};
}  // namespace rocketride::store::filter::msservices
