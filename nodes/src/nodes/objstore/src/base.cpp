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
///	@returns
///		Error or the new client
//-----------------------------------------------------------------
ErrorOr<SharedPtr<Aws::S3::S3Client>> IBaseInstance::getClient(
    const IServiceConfig &config) noexcept {
    // Step 1: where to send, the label and the token
    auto credential = egress::nodeCredential(config);
    if (!credential) return credential.ccode();

    return _call([&] {
        // Step 2: a client that reads nothing from its environment. With
        // IMDS off and a fixed region the SDK asks no instance metadata
        // service, profile or variable for a region; the system proxy is
        // never used (allowSystemProxy is off by default), so the engine's
        // HTTPS_PROXY, the proxy's CONNECT listener, is never in the way
        Aws::Client::ClientConfigurationInitValues init;
        init.shouldDisableIMDS = true;
        Aws::Client::ClientConfiguration clientCfg{init};
        clientCfg.allowSystemProxy = false;
        clientCfg.region = Text{ProxyRegion};

        // Step 3: unchanged through the proxy. The client is shared by the
        // scanner threads, so the connection pool must be large enough to
        // avoid serializing them. Keep this in sync with the thread-count
        // cap in store/core/scan.cpp (m_threadCount <= 64)
        clientCfg.connectTimeoutMs = 30'000;
        clientCfg.requestTimeoutMs = 120'000;
        clientCfg.maxConnections = 64;

        // Step 4: the proxy, its own TLS verified (under k8s with the CA
        // the task file names), and no redirect followed: a redirect would
        // carry the label and the token to wherever it pointed
        clientCfg.endpointOverride = credential->url;
        clientCfg.scheme = credential->url.startsWith("https://")
                               ? Aws::Http::Scheme::HTTPS
                               : Aws::Http::Scheme::HTTP;
        clientCfg.verifySSL = true;
        if (credential->ca) clientCfg.caFile = credential->ca;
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

        // Step 6: path style (the bucket is the path's first segment, which
        // the connection's rules read), through the proxy signer
        SharedPtr<Aws::S3::S3Client> client = Aws::MakeShared<ProxyS3Client>(
            AllocTag, clientCfg,
            Aws::MakeShared<ProxySigner>(AllocTag, credential->label,
                                         credential->token));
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
///		from the old url and access key gets a new key, and so one full
///		scan
//-----------------------------------------------------------------
Error IBaseEndpoint::getConfigSubKey(Text &key) noexcept {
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

//-----------------------------------------------------------------
/// @details
///		Whether a bucket exists. A store answers a HeadObject for a
///		missing object and one in a missing bucket alike, 404 with no
///		body, so a stat asks this before it calls an object deleted.
///		Asked once per run with HeadBucket (HEAD /<bucket>, which the s3
///		type's rules allow on a listed bucket) and remembered on the
///		endpoint, for every instance of the run: 200 is true, 404 is
///		false. Anything else (a refusal, a 403, a 5xx, no response) is
///		an error, not remembered, so a later stat asks again
///	@param[in]	client
///		The client to ask with (a copy: an error drops it, never the
///		caller's)
///	@param[in]	bucket
///		The bucket
///	@returns
///		Error, or whether the bucket exists
//-----------------------------------------------------------------
ErrorOr<bool> IBaseEndpoint::bucketExists(SharedPtr<Aws::S3::S3Client> client,
                                          const Text &bucket) noexcept {
    // One question per bucket per run, whatever thread asks it
    auto guard = m_bucketExistsLock.acquire();
    if (auto found = m_bucketExists.find(bucket); found != m_bucketExists.end())
        return found->second;

    auto outcome =
        client->HeadBucket(Aws::S3::Model::HeadBucketRequest().WithBucket(bucket));
    if (outcome.IsSuccess()) {
        m_bucketExists[bucket] = true;
        return true;
    }

    const auto &error = outcome.GetError();
    if (!refusedByProxy(error) &&
        error.GetResponseCode() == Aws::Http::HttpResponseCode::NOT_FOUND) {
        m_bucketExists[bucket] = false;
        return false;
    }
    return errorFromS3Error(client, _location, error, bucket);
}

//-----------------------------------------------------------------
/// @details
///		Remember that a bucket answered a request of this run, so a stat
///		needs no HeadBucket for it
///	@param[in]	bucket
///		The bucket
//-----------------------------------------------------------------
void IBaseEndpoint::bucketAnswered(const Text &bucket) noexcept {
    auto guard = m_bucketExistsLock.acquire();
    m_bucketExists[bucket] = true;
}
}  // namespace engine::store::filter::baseObjectStore