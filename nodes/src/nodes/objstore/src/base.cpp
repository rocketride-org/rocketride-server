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
///		A proxy refusal's text, fit for an error message: printable
///		ASCII only, at most 300 characters
///	@param[in]	text
///		The text as the response held it
//-----------------------------------------------------------------
static Text refusalText(TextView text) noexcept {
    Text out;
    for (const auto chr : text) {
        if (out.size() >= 300) break;
        if (chr >= 0x20 && chr < 0x7f) out += chr;
    }
    return out;
}

//-----------------------------------------------------------------
/// @details
///		The error of a response: the proxy's own refusal read from its
///		JSON, any other error as S3's XML error reader reads it
///	@param[in]	response
///		The response
//-----------------------------------------------------------------
Aws::Client::AWSError<Aws::Client::CoreErrors> ProxyS3Client::BuildAWSError(
    const std::shared_ptr<Aws::Http::HttpResponse> &response) const {
    // The store's error, or no response at all: as S3 reads it
    if (!response || !response->HasHeader("x-rr-proxy") ||
        response->GetHeader("x-rr-proxy") != "refused")
        return Aws::Client::AWSXMLClient::BuildAWSError(response);

    // The proxy's: its JSON body, read before S3's reader, which reads
    // nothing it can use from it
    Text body;
    auto &stream = response->GetResponseBody();
    body.assign(std::istreambuf_iterator<char>(stream),
                std::istreambuf_iterator<char>());
    auto error = Aws::Client::AWSXMLClient::BuildAWSError(response);

    Text code, message;
    if (auto parsed = json::parse(body); parsed && parsed->isObject()) {
        if ((*parsed)["error"].isString())
            code = refusalText((*parsed)["error"].asString());
        if ((*parsed)["message"].isString())
            message = refusalText((*parsed)["message"].asString());
    }
    // A HEAD's answer has no body (a stat): the proxy names its code and
    // sentence in a header too, "<code>: <sentence>"
    if (!code && !message && response->HasHeader("x-rr-proxy-error")) {
        const auto reason = refusalText(response->GetHeader("x-rr-proxy-error"));
        const auto colon = reason.find(": ");
        if (colon == Text::npos)
            message = reason;
        else {
            code = reason.substr(0, colon);
            message = reason.substr(colon + 2);
        }
    }
    error.SetExceptionName(code ? code : Text{"refused"});
    error.SetMessage(message);

    // A refusal is the proxy's decision: asking again gets the same one
    error.SetRetryableType(Aws::Client::RetryableType::NOT_RETRYABLE);
    return error;
}

//-----------------------------------------------------------------
/// @details
///		This function will take the service config and return a new
///		aws client aimed at the egress proxy. The store, its keys and
///		its region are the node's S3 connection's: the client sends
///		every request to the connection's proxy URL (<proxy>/h/s3) in
///		path style, with the node's label and the engine's token, and
///		the proxy signs it with the connection's key. Fails closed when
///		the config holds no credential or the task named no proxy
///	@param[in]	config
///		The endpoint's config, the credential's resolved value in it
///	@param[out]	trust
///		Takes the connection's own CA bundle, where it names one. The
///		CALLER owns it, because the SDK reads the file for as long as
///		the client lives and the client outlives this call
///	@returns
///		Error or the new client
//-----------------------------------------------------------------
ErrorOr<SharedPtr<Aws::S3::S3Client>> IBaseInstance::getClient(
    const IServiceConfig &config, egress::TrustBundle &trust) noexcept {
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

    // A connection's own CA is the certificate TEXT, trusted BESIDE the
    // usual roots: the SDK replaces its trust set with the file it is
    // given, so the bundle is the engine's roots PLUS this certificate, and
    // it is held for as long as the client built from it
    // DROPPED FIRST, so a client built without a CA cannot inherit a bundle
    // from an earlier build of the same holder, and built only when
    // verification is ON: with it off a CA beside it is IGNORED, which is
    // the documented rule, so parsing one would make a damaged certificate
    // fail a start that the off switch says should not care
    trust = {};
    if (const Text ca = fields->lookup<Text>("caCertificate", "");
        !ca.empty() && egress::verifyCertificate(*fields)) {
        auto bundle = egress::TrustBundle::make(ca);
        if (!bundle) return bundle.ccode();
        trust = _mv(*bundle);
    }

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
        clientCfg.endpointOverride = endpoint;
        clientCfg.scheme = endpoint.startsWith("https://")
                               ? Aws::Http::Scheme::HTTPS
                               : Aws::Http::Scheme::HTTP;
        clientCfg.verifySSL = egress::verifyCertificate(*fields);
        if (!clientCfg.verifySSL)
            LOG(Always, "This connection's certificate verification is OFF "
                        "for an s3 endpoint: its traffic can be intercepted");
        else if (trust)
            // Its own CA beside the engine's roots, never instead of them
            clientCfg.caFile = trust.path();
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

    auto clientOr = getClient(endpoint.config, m_trust);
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
///		void
/// @notes
///		The key never starts with "/", for either service: the request
///		path is /<bucket>/<key>, and a leading "/" would make an empty
///		segment (/bucket//key), which the egress proxy refuses
//-----------------------------------------------------------------
void IBaseEndpoint::extractBucketAndKeyFromPath(TextView path, Text &bucket,
                                                Text &prefixOrKey) noexcept {
    _const auto delimiter = '/';

    prefixOrKey = path;
    while (prefixOrKey.starts_with(delimiter)) prefixOrKey.erase(0, 1);

    Path fullPath{prefixOrKey};
    if (!fullPath.count()) {
        bucket.clear();
        prefixOrKey.clear();
        return;
    }

    // fullPath[0] is a bucket's name, the rest is the key
    Path bucketPath{fullPath[0]};
    bucket = bucketPath.gen();
    prefixOrKey.erase(0, std::min(prefixOrKey.size(), bucket.size()));
    while (prefixOrKey.starts_with(delimiter)) prefixOrKey.erase(0, 1);
}

//-----------------------------------------------------------------
/// @details
///		Creates AWS S3 request structure and fills the bucket name
/// 	and AWS object path which are extracted from passed RocketRide
/// 	object path
///	@param[in]	path
///		original path
template <class S3Request>
S3Request IBaseEndpoint::makeRequest(TextView path) noexcept {
    Text bucket, key;
    extractBucketAndKeyFromPath(path, bucket, key);

    return S3Request().WithKey(key).WithBucket(bucket);
}

//-----------------------------------------------------------------
/// @details
///		Creates AWS S3 request structure and fills the bucket name
/// 	and AWS object path which are extracted from passed RocketRide
/// 	object url
///	@param[in]	url
///		original url
template <class S3Request>
S3Request IBaseEndpoint::makeRequest(const Url &url) noexcept {
    Text path;
    if (auto ccode = Url::toPath(url, path)) {
        LOG(Error, ccode);
        return {};
    }
    return makeRequest<S3Request>(path.toView());
}
}  // namespace engine::store::filter::baseObjectStore