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

//-----------------------------------------------------------------------------
//
//	Declares the base object store for working with S3 and compat obj store
//	services.
//
//-----------------------------------------------------------------------------
#include "s3.hpp"

// std::once_flag and std::call_once, for the notices this node logs once
// per process: MSVC pulls this in through other headers and libstdc++
// does not have to
#include <mutex>

namespace engine::store::filter::baseObjectStore {
//-----------------------------------------------------------------
/// @details
///		Prepares a request for the proxy: the node's label and the
///		engine's token in the proxy's headers, and the body's payload
///		hash as the proxy takes it. Anything a signer would have
///		written is removed, so no signature, session token or signing
///		date leaves the node: the proxy writes them all
///	@param[in]	request
///		The request, as the SDK built it
///	@returns
///		true
//-----------------------------------------------------------------
bool ProxySigner::SignRequest(Aws::Http::HttpRequest &request) const {
    request.DeleteHeader(Aws::Http::AUTHORIZATION_HEADER);
    request.DeleteHeader(Aws::Http::AWS_SECURITY_TOKEN);
    request.DeleteHeader(Aws::Http::AWS_DATE_HEADER);
    request.SetHeaderValue(egress::CredentialHeader, m_label);
    request.SetHeaderValue(egress::EngineHeader, m_token);

    // The binding the request is made for, read as it is sent (R396): the
    // one current on this thread, or the one a task carried from where it
    // was submitted (BindingExecutor); NoBinding for engine-level work, so
    // the request always names a binding part (it is hooked)
    request.SetHeaderValue(egress::BindingHeader, egress::sentBinding());

    // An aws-chunked body with a trailing checksum names its trailer; any
    // other body is sent unhashed
    request.SetHeaderValue(
        "x-amz-content-sha256",
        Text{request.HasHeader(Aws::Http::AWS_TRAILER_HEADER) ? UnsignedTrailer
                                                              : UnsignedPayload});
    return true;
}



//-----------------------------------------------------------------
/// @details
///		A NEW S3 CLIENT FROM THE NODE'S OWN CONNECTION, asked for from
///		the server: the store's endpoint, its keys and its region are
///		the connection's, the client signs each request itself, and it
///		sends them to that endpoint in path style. Fails closed when
///		the config holds no credential record, when the server refuses
///		the fetch, or when the connection names no host.
///
///		THE CLIENT OWNS ITS CA FILE where the connection names a CA:
///		what comes back is an aliasing pointer holding the bundle, so
///		the file lives exactly as long as the last holder of this
///		client
///	@param[in]	config
///		The endpoint's config, with the server's credential record in it
///	@returns
///		Error or the new client
//-----------------------------------------------------------------
ErrorOr<SharedPtr<Aws::S3::S3Client>> IBaseInstance::getClient(
    const IServiceConfig &config) noexcept {
    // Step 1: the connection's own fields, asked for from the server
    auto fields = egress::credentialFields(config, "s3"_tv);
    if (!fields) return fields.ccode();

    const Text endpoint = fields->lookup<Text>("endpoint", "");
    const Text region = fields->lookup<Text>("region", "");
    const Text accessKeyId = fields->lookup<Text>("accessKeyId", "");
    const Text secretAccessKey = fields->lookup<Text>("secretAccessKey", "");
    const Text sessionToken = fields->lookup<Text>("sessionToken", "");
    if (endpoint.empty() || accessKeyId.empty() || secretAccessKey.empty())
        return APERR(Ec::InvalidParam,
                     "This node's connection is missing its endpoint, access "
                     "key id or secret");

    // THE ENDPOINT IS PARSED ONCE, AND WHAT IS CHECKED IS WHAT IS SENT
    //
    // Four things went wrong here in turn, each found by a review of the
    // last. A literal "https://" prefix test meant "HTTPS://host" - which
    // the server's own check takes, because it PARSES the scheme rather
    // than matching text - ran in CLEAR, with the object data and the
    // session token header. Taking the scheme off the string the SDK is
    // given then turned "http://" into an EMPTY override, which is the
    // SDK's "no override": it resolves Amazon's own regional endpoint, so
    // such a connection would have signed its requests and sent them,
    // token and all, to Amazon. The first "://" anywhere was taken as the
    // scheme mark, so an endpoint naming no scheme but holding one later
    // was cut to a different host. And the host was checked by its SHAPE
    // while the whole REMAINDER of the input was handed on, so bytes the
    // check skipped past still reached the SDK: an embedded NUL ends a C
    // string, and a "#" ended the host before an "@" could be seen.
    //
    // So: every byte of the endpoint is one this node allows; the host is
    // a WHITELIST rather than "whatever is not a delimiter"; and the
    // override handed to the SDK is BUILT FROM THE PARSED PARTS, so what
    // was checked is what is sent
    Text address = endpoint;
    address.trim();

    // Step 1: NO BYTE THAT COULD MEAN SOMETHING ELSE FURTHER ON. A NUL
    // ends a C string, a control byte or a space can split a URL in
    // whatever parses it next, and a query or a fragment has no place in
    // a store's address
    for (const auto c : address) {
        const auto byte = _cast<unsigned char>(c);
        if (byte < 0x20 || byte == 0x7F || c == ' ')
            return APERR(Ec::InvalidParam,
                         "This node's S3 connection's endpoint holds a "
                         "character that cannot be in an address");
        if (c == '?' || c == '#')
            return APERR(Ec::InvalidParam,
                         "This node's S3 connection's endpoint holds a query "
                         "or a fragment: a store's address is a scheme, a "
                         "host, a port and at most a base path");
    }

    // Step 2: the scheme, a prefix of LETTERS, read without case
    bool clear = false;
    {
        const auto mark = address.find("://");
        iText named;
        if (mark != Text::npos) named = address.substr(0, mark);

        bool letters = !named.empty();
        for (const auto c : named)
            if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')))
                letters = false;

        if (!letters)
            return APERR(Ec::InvalidParam,
                         "This node's S3 connection names no scheme in its "
                         "endpoint: give the store's address as "
                         "https://host[:port], or http://host[:port] for a "
                         "local emulator");

        clear = named == "http";
        address.erase(0, mark + 3);
    }

    // Step 3: the authority, and the host and port out of it
    Text host;
    Text port;
    Text base;
    {
        const auto slash = address.find('/');
        const Text authority =
            slash == Text::npos ? address : address.substr(0, slash);
        base = slash == Text::npos ? Text{} : address.substr(slash);

        // A path that begins with an empty segment is what a SECOND
        // scheme leaves behind ("https://http://host"), not a base path
        if (base.starts_with("//"))
            return APERR(Ec::InvalidParam,
                         "This node's S3 connection's endpoint names more "
                         "than one scheme, or a path that begins with an "
                         "empty segment");

        // USERINFO IS REFUSED, looked for in the WHOLE authority: the
        // request is signed with the connection's own key, a user in the
        // endpoint is no part of that, and the SDK's parser and the
        // server's check need not agree on where an authority ends
        if (authority.find('@') != Text::npos)
            return APERR(Ec::InvalidParam,
                         "This node's S3 connection's endpoint names a user: "
                         "give the store's address alone, and its keys in "
                         "the connection's own fields");

        host = authority;
        if (authority.starts_with("[")) {
            const auto close = authority.find(']');
            if (close == Text::npos)
                return APERR(Ec::InvalidParam,
                             "This node's S3 connection's endpoint opens an "
                             "address in brackets and does not close it");
            host = authority.substr(0, close + 1);
            const Text rest = authority.substr(close + 1);
            if (!rest.empty()) {
                if (!rest.starts_with(":"))
                    return APERR(Ec::InvalidParam,
                                 "This node's S3 connection's endpoint has "
                                 "something other than a port after its "
                                 "address");
                port = rest.substr(1);
            }
        } else if (const auto colon = authority.find(':');
                   colon != Text::npos) {
            host = authority.substr(0, colon);
            port = authority.substr(colon + 1);
        }
    }

    // Step 4: THE HOST IS A WHITELIST. A name is letters, digits, ".",
    // "-" and "_"; a bracketed literal is hex digits, ":" and "."
    // between its brackets. Anything else is not a host this node will
    // send a signed request to
    if (host.empty())
        return APERR(Ec::InvalidParam,
                     "This node's S3 connection names no host in its "
                     "endpoint, only a port");

    if (host.starts_with("[")) {
        if (host.size() <= 2 || !host.ends_with("]"))
            return APERR(Ec::InvalidParam,
                         "This node's S3 connection names no host in its "
                         "endpoint");
        for (size_t at = 1; at + 1 < host.size(); ++at) {
            const auto c = host[at];
            const bool hex = (c >= '0' && c <= '9') ||
                             (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
            if (!hex && c != ':' && c != '.')
                return APERR(Ec::InvalidParam,
                             "This node's S3 connection's endpoint holds an "
                             "address in brackets that is not an IP address");
        }
    } else {
        for (const auto c : host) {
            const bool word = (c >= '0' && c <= '9') ||
                              (c >= 'a' && c <= 'z') ||
                              (c >= 'A' && c <= 'Z');
            if (!word && c != '.' && c != '-' && c != '_')
                return APERR(Ec::InvalidParam,
                             "This node's S3 connection's endpoint holds a "
                             "host name with a character that cannot be in "
                             "one");
        }
    }

    if (!port.empty()) {
        bool digits = true;
        for (const auto c : port)
            if (c < '0' || c > '9') digits = false;
        if (!digits)
            return APERR(Ec::InvalidParam,
                         "This node's S3 connection's endpoint names "
                         "something other than a number as its port");
    }

    // A BASE PATH is allowed, because some S3-compatible gateways serve a
    // store under one, but only of bytes a path may hold
    for (const auto c : base) {
        const bool word = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
                          (c >= 'A' && c <= 'Z');
        if (!word && c != '/' && c != '.' && c != '-' && c != '_' &&
            c != '~' && c != '%')
            return APERR(Ec::InvalidParam,
                         "This node's S3 connection's endpoint holds a base "
                         "path with a character that cannot be in one");
    }

    // Step 5: THE OVERRIDE IS BUILT FROM WHAT WAS CHECKED, never from the
    // remainder of the input: the SDK is given this host, this port and
    // this base path, and nothing else of what a person typed
    const Text served =
        _ts(host, port.empty() ? Text{} : _ts(":", port), base);

    // A connection's own CA is the certificate TEXT, trusted BESIDE the
    // usual roots: the SDK replaces its trust set with the file it is
    // given, so the bundle is the engine's roots PLUS this certificate, and
    // it is held for as long as the client built from it
    // Built per CLIENT, not per holder, and only when verification is ON:
    // with it off a CA beside it is IGNORED, which is the documented rule,
    // so parsing one would make a damaged certificate fail a start that the
    // off switch says should not care. Nothing is kept on this object, so
    // there is no slot for a stale bundle to sit in either
    Opt<egress::TrustBundle> held;
    if (const Text ca = fields->lookup<Text>("caCertificate", "");
        !ca.empty() && egress::verifyCertificate(*fields)) {
        auto bundle = egress::TrustBundle::make(ca);
        if (!bundle) return bundle.ccode();
        held = _mv(*bundle);
    }

    // WHETHER caFile CAN BE APPLIED, decided here rather than inside the
    // lambda below: _call is a macro, so the whole lambda is one of its
    // arguments and no preprocessor directive may appear inside it
#if ROCKETRIDE_PLAT_WIN
    // WINDOWS: caFile does NOTHING. This SDK build ships the WinHTTP client
    // only (there is no curl client in the tree) and the SDK's own header
    // says caFile is for clients not using the default trust store - so the
    // connection's CA cannot be applied and verification goes to the
    // Windows certificate store. Said once, plainly, rather than left to
    // look as though the field had taken effect. NOT refused: a
    // connection shared with Linux engines may name a CA the Windows store
    // already trusts, and refusing would break a case that works
    const bool applyCaFile = false;
    // ONCE FOR THE PROCESS, not once per client: a client is built per pipe
    // instance and again after every error, and the node's documentation
    // says this is said "once when it starts". A person reading a log for
    // the reason their CA is not working needs it to be findable, not
    // repeated a hundred times
    static std::once_flag windowsNotice;
    if (held)
        std::call_once(windowsNotice, [] {
            LOG(Always,
                "This connection names its own CA certificate, and on "
                "Windows this node cannot apply it: an s3 endpoint is "
                "verified against the Windows certificate store. Install "
                "that CA in the Windows certificate store for this engine "
                "to trust the store's certificate");
        });
#else
    const bool applyCaFile = true;
#endif

    return _call([&] {
        // Step 2: a client that reads nothing from its environment. With
        // IMDS off and a fixed region the SDK asks no instance metadata
        // service, profile or variable for a region; the system proxy is
        // never used (allowSystemProxy is off by default), so the engine's
        // HTTPS_PROXY (the server's own proxy today, the CONNECT listener
        // once E8, R77, points it there) is never in the way
        Aws::Client::ClientConfigurationInitValues init;
        init.shouldDisableIMDS = true;
        Aws::Client::ClientConfiguration clientCfg{init};
        clientCfg.allowSystemProxy = false;
        // The connection's region, or the SDK's default when it names none
        if (!region.empty()) clientCfg.region = region;

        // Step 3: the client is shared by the
        // scanner threads, so the connection pool must be large enough to
        // avoid serializing them. Keep this in sync with the thread-count
        // cap in store/core/scan.cpp (m_threadCount <= 64)
        clientCfg.connectTimeoutMs = 30'000;
        clientCfg.requestTimeoutMs = 120'000;
        clientCfg.maxConnections = 64;

        // Step 4: the PROVIDER's own address, its TLS verified unless the
        // connection says otherwise, and no redirect followed: a redirect
        // would carry the signature to wherever it pointed
        clientCfg.endpointOverride = served;
        clientCfg.scheme =
            clear ? Aws::Http::Scheme::HTTP : Aws::Http::Scheme::HTTPS;
        clientCfg.verifySSL = egress::verifyCertificate(*fields);

        // ONE LINE WHEN THE TRAFFIC IS IN CLEAR and the connection holds a
        // key to sign with: a local emulator is the reason the form takes
        // http at all, and a person reading the log should see which of
        // their connections is sending its data unencrypted. It names no
        // value, as every line here does
        // ONCE FOR THE PROCESS, like the notice above
        static std::once_flag clearNotice;
        if (clear)
            std::call_once(clearNotice, [] {
                LOG(Always,
                    "This connection's endpoint is http, so this s3 node's "
                    "requests - their object data, and the session token "
                    "when the connection holds one - are sent unencrypted. "
                    "Only a local emulator should be reached this way");
            });
        if (!clientCfg.verifySSL)
            LOG(Always, "This connection's certificate verification is OFF "
                        "for an s3 endpoint: its traffic can be intercepted");
        else if (held && applyCaFile)
            // Its own CA beside the engine's roots, never instead of them
            clientCfg.caFile = held->path();
        clientCfg.followRedirects =
            Aws::Client::FollowRedirectsPolicy::NEVER;

        // Step 5: a checksum only where the operation requires one
        // (PutObjectTagging, sent as a header), never a body the SDK
        // would send aws-chunked for one it chose to add; and no
        // response checksum asked for. Set here, so the environment's
        // AWS_REQUEST_CHECKSUM_CALCULATION never decides
        clientCfg.checksumConfig.requestChecksumCalculation =
            Aws::Client::RequestChecksumCalculation::WHEN_REQUIRED;
        clientCfg.checksumConfig.responseChecksumValidation =
            Aws::Client::ResponseChecksumValidation::WHEN_REQUIRED;

        // Step 5b: a task the SDK runs on its own threads (an async call)
        // carries the binding current where it was submitted (R396), so
        // the signer names it there as on the calling thread. The SDK's
        // own executor still runs it
        clientCfg.executor =
            Aws::MakeShared<BindingExecutor>(AllocTag, clientCfg.executor);

        // Step 6: path style (the bucket is the path's first segment),
        // signed with the connection's OWN keys. A session token rides with
        // them when the connection has one
        Aws::Auth::AWSCredentials keys{std::string{accessKeyId},
                                       std::string{secretAccessKey},
                                       std::string{sessionToken}};
        SharedPtr<Aws::S3::S3Client> client = Aws::MakeShared<Aws::S3::S3Client>(
            AllocTag, _mv(keys), clientCfg,
            Aws::Client::AWSAuthV4Signer::PayloadSigningPolicy::Never,
            /*useVirtualAddressing*/ false);

        // THE CLIENT OWNS ITS CA FILE. The SDK reads caFile on every
        // request rather than at build, and the bundle's destructor unlinks
        // it, so the file has to outlive the LAST holder of this client -
        // not the holder of whichever bundle slot happened to be current.
        // A scan client handed to a worker thread, then rebuilt after an
        // error, would otherwise have its file deleted underneath it.
        //
        // An aliasing shared_ptr does it: every copy of what is returned
        // keeps the pair alive, so the file goes when the last user of THIS
        // client does and a rebuild cannot touch it
        if (held) {
            auto pair = std::make_shared<
                std::pair<SharedPtr<Aws::S3::S3Client>, egress::TrustBundle>>(
                _mv(client), _mv(*held));
            return SharedPtr<Aws::S3::S3Client>(pair, pair->first.get());
        }
        return client;
    });
}

//-------------------------------------------------------------------------
/// @details
///		Begins operations on this filter. Sets up commonly used members
///	@param[in]	mode
///		Mode that endpoint is opened in
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IBaseInstance::beginFilterInstance() noexcept {
    if (auto ccode = ensureClient()) return ccode;
    return Parent::beginFilterInstance();
}

//-------------------------------------------------------------------------
/// @details
///		Get AWS S3 client
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IBaseInstance::ensureClient() noexcept {
    if (m_streamClient) return {};

    auto clientOr = getClient(endpoint.config);
    if (!clientOr) return clientOr.ccode();

    m_streamClient = _mv(*clientOr);

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Begins operations on this filter. Sets up commonly used members
///	@param[in]	openMode
///		Mode that endpoint is opened in
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IBaseEndpoint::beginEndpoint(OPEN_MODE openMode_) noexcept {
    return Parent::beginEndpoint(openMode_);
}

//-----------------------------------------------------------------
/// @details
///		Make static, finalized configs. The store and its key are the
///		connection's now, which the node never sees, so the key is the
///		buckets the node reaches, sorted (and a target's store path):
///		it keys the endpoint's URL and its key store. A node converted
///		from the old url and access key keeps its old key instead (the
///		server fills its stateKey), so it neither scans in full again nor
///		names its objects anew
//-----------------------------------------------------------------
Error IBaseEndpoint::getConfigSubKey(Text &key) noexcept {
    // A converted node keeps its old key (O14/A9), as the old node made it
    // (base.cpp:173-181 @ ae8ec0dd78): the url and access key the server
    // filled in, and a target's store path after them. Its delta state and
    // every object URL stay where they were
    if (m_storeConfig.stateKey) {
        if (config.serviceMode == SERVICE_MODE::SOURCE)
            key = m_storeConfig.stateKey;
        else
            key = _ts(m_storeConfig.stateKey, "/", config.storePath);
        return {};
    }

    auto buckets = m_storeConfig.buckets;
    std::sort(buckets.begin(), buckets.end());
    Text joined;
    for (const auto &bucket : buckets) {
        if (joined) joined += ",";
        joined += bucket;
    }

    if (config.serviceMode == SERVICE_MODE::SOURCE) {
        key = _ts(CredentialType, "/", joined);
    } else {
        key = _ts(CredentialType, "/", joined, "/", config.storePath);
    }
    return {};
}

//-----------------------------------------------------------------
/// @details
///		This function is called as one of the last steps in
///     construction of the endpoint. We will use it to parse
///     the aws information
///	@param[in]	jobConfig
///		The full job config
///	@param[in]	taskConfig
///		The task info
///	@param[in]	serviceConfig
///		The service config
///	@returns
///		Error
//-----------------------------------------------------------------
Error IBaseEndpoint::setConfig(const json::Value &jobConfig,
                               const json::Value &taskConfig,
                               const json::Value &serviceConfig) noexcept {
    // Let the parent decode everything first
    if (auto ccode = Parent::setConfig(jobConfig, taskConfig, serviceConfig))
        return ccode;

    // Then parse the bucket out
    if (auto ccode = AWSConfig::__fromJson(config, m_storeConfig)) return ccode;
    return {};
}

//-----------------------------------------------------------------
/// @details
///		This function will take a path and a service type (aws/objstore) and
///     split it to a bucket name and the rest
///	@param[in]	path
///		original path
/// @param[out]	bucket
///		extracted bucket name
/// @param[out]	prefixOrKey
///		extracted prefix (full folder name) or key (full file name)
///	@returns
///		An error when the bucket is not one this node lists
/// @notes
///		The key never starts with "/", for either service: the request
///		path is /<bucket>/<key>, and a leading "/" would make an empty
///		segment (/bucket//key), which no store accepts
//-----------------------------------------------------------------
Error IBaseEndpoint::extractBucketAndKeyFromPath(TextView path, Text &bucket,
                                                 Text &prefixOrKey) noexcept {
    _const auto delimiter = '/';

    prefixOrKey = path;
    while (prefixOrKey.starts_with(delimiter)) prefixOrKey.erase(0, 1);

    Path fullPath{prefixOrKey};
    if (!fullPath.count()) {
        // A PATH WITH NO SEGMENT NAMES NO BUCKET, and it used to be
        // answered with success and an empty one - which every caller
        // then put in a request. Under path style a request with no
        // bucket and no key is the SERVICE ROOT, whose answer on S3 is
        // the account's bucket list: the one request this node never
        // makes. The root of a SCAN is handled before this is called
        // (scan.cpp lists the node's own buckets with no request), so
        // nothing legitimate arrives here with nothing in it
        bucket.clear();
        prefixOrKey.clear();
        return APERR(Ec::InvalidParam,
                     "This path names no bucket, so there is nothing for "
                     "the node to reach");
    }

    // fullPath[0] is a bucket's name, the rest is the key
    Path bucketPath{fullPath[0]};
    bucket = bucketPath.gen();
    prefixOrKey.erase(0, std::min(prefixOrKey.size(), bucket.size()));
    while (prefixOrKey.starts_with(delimiter)) prefixOrKey.erase(0, 1);

    // A BUCKET THE NODE DOES NOT LIST is one its connection was never
    // asked to grant, so no request is built for it - whatever named it.
    // This is the only place a bucket name comes out of a path, which is
    // why the check is here and not at each of the operations
    if (!m_storeConfig.lists(bucket))
        return APERR(Ec::InvalidParam,
                     _ts("The bucket '", bucket,
                         "' is not in buckets: list it there, and in the "
                         "node's S3 connection, before the node reaches it"));

    return {};
}

//-----------------------------------------------------------------
/// @details
///		Creates AWS S3 request structure and fills the bucket name
/// 	and AWS object path which are extracted from passed RocketRide
/// 	object path
///	@param[in]	path
///		original path
///	@returns
///		The request, or the refusal of a bucket the node does not list:
///		there is no request for one, so a caller cannot send it by
///		forgetting to look
template <class S3Request>
ErrorOr<S3Request> IBaseEndpoint::makeRequest(TextView path) noexcept {
    Text bucket, key;
    if (auto ccode = extractBucketAndKeyFromPath(path, bucket, key))
        return ccode;

    return S3Request().WithKey(key).WithBucket(bucket);
}

//-----------------------------------------------------------------
/// @details
///		Creates AWS S3 request structure and fills the bucket name
/// 	and AWS object path which are extracted from passed RocketRide
/// 	object url
///	@param[in]	url
///		original url
///	@returns
///		The request, or the refusal. A url that is not a path USED TO be
///		logged and answered with an EMPTY request, which named no bucket
///		and no key and was sent as it came
template <class S3Request>
ErrorOr<S3Request> IBaseEndpoint::makeRequest(const Url &url) noexcept {
    Text path;
    if (auto ccode = Url::toPath(url, path)) return ccode;
    return makeRequest<S3Request>(path.toView());
}
}  // namespace engine::store::filter::baseObjectStore