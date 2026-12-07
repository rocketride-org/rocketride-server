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
//  Declares the base object store for working with S3 and compat obj store
//  services.
//
//-----------------------------------------------------------------------------
#pragma once
#include <engLib/eng.h>

#include "./headers.h"

namespace engine::store::filter::baseObjectStore {
class IBaseEndpoint;
class IBaseInstance;
class IBaseGlobal;

//-------------------------------------------------------------------------
///  @details
///    The trace flag for this filter
//-------------------------------------------------------------------------
_const auto Level = Lvl::ServiceObjectStore;

//-------------------------------------------------------------------------
///  @details
///    The S3 connection's credential type, and the config field its
///    scopes are read from (the services files' "credentials" block)
//-------------------------------------------------------------------------
_const auto CredentialType = "s3"_tv;
_const auto BucketsField = "buckets"_tv;

// The old endpoint key a converted node keeps (O14/A9): the server fills the
// conversion's pin to it from the run's connection, or leaves the field out
_const auto StateKeyField = "stateKey"_tv;

//-------------------------------------------------------------------------
///  @details
///    The region every request is made for. The proxy signs each request
///    again for the connection's own region, so this one only has to be
///    fixed: the SDK then never asks the environment, a profile or the
///    instance metadata service for one
//-------------------------------------------------------------------------
_const auto ProxyRegion = "us-east-1"_tv;

//-------------------------------------------------------------------------
///  @details
///    The payload hashes the node sends in x-amz-content-sha256: a body
///    not hashed, and an aws-chunked body with unsigned chunks and a
///    trailing checksum. The proxy takes both; a body signed chunk by
///    chunk it refuses, so none is ever sent
//-------------------------------------------------------------------------
_const auto UnsignedPayload = "UNSIGNED-PAYLOAD"_tv;
_const auto UnsignedTrailer = "STREAMING-UNSIGNED-PAYLOAD-TRAILER"_tv;

//-------------------------------------------------------------------------
// Define our configuration info. The store, its keys and its region are
// the node's S3 connection's (Settings > Agent Connections), which the
// egress proxy signs each request with; the node holds none of them
//-------------------------------------------------------------------------
struct AWSConfig {
    /// The buckets the node may reach: its `buckets` field, the scope its
    /// S3 connection must grant. A target's is its store path's bucket
    std::vector<Text> buckets;
    bool deleted = false;
    /// The old endpoint key a converted node keeps (O14/A9), as the server
    /// filled it: the old url, "/", the access key ID. Empty when the node
    /// was never converted, or its connection is for another store
    Text stateKey;

    //---------------------------------------------------------------------
    /// @details
    ///		Whether a bucket is one of the listed ones
    ///	@param[in]	bucket
    ///		The bucket's name
    //---------------------------------------------------------------------
    bool lists(TextView bucket) const noexcept {
        return std::find(buckets.begin(), buckets.end(), bucket) !=
               buckets.end();
    }

    //---------------------------------------------------------------------
    /// @details
    ///		Parse the service information from the given json. A source's
    ///		buckets are its `buckets` field, and every include path must be
    ///		in one of them: the path's first segment is its bucket, and a
    ///		bucket not listed is one the connection was never asked to
    ///		grant. A target's bucket is its store path's first segment
    ///	@param[in]	serviceConfig
    ///		The endpoint's config
    ///	@param[out]	awsConfig
    ///		Recieves the info
    ///	@returns
    ///		Error
    //---------------------------------------------------------------------
    static Error __fromJson(IServiceConfig &serviceConfig,
                            AWSConfig &awsConfig) noexcept {
        // Step 1: the buckets listed, in order, without repeats
        const auto &listed = serviceConfig.serviceConfig[BucketsField];
        if (!listed.isNull()) {
            if (!listed.isArray())
                return APERR(Ec::InvalidParam,
                             "buckets is not a list of bucket names");
            for (const auto &item : listed) {
                if (!item.isString() || item.asString().empty())
                    return APERR(Ec::InvalidParam,
                                 "buckets holds a value that is not a bucket "
                                 "name");
                Text bucket = item.asString();
                if (!awsConfig.lists(bucket))
                    awsConfig.buckets.push_back(_mv(bucket));
            }
        }

        if (serviceConfig.serviceMode == SERVICE_MODE::SOURCE) {
            // Step 2: a source's include paths, each in a listed bucket (an
            // item is its path string, or {path, ...} in older pipelines)
            for (const auto &item : serviceConfig.serviceConfig["include"]) {
                const auto include = ap::file::Selections::selectionItem(item);
                Text path;
                if (auto ccode = include.lookupAssign("path", path))
                    return ccode;
                Path includePath{path};
                Text bucket;
                if (includePath.count()) bucket = Path{includePath[0]}.gen();
                if (!bucket || !awsConfig.lists(bucket))
                    return APERR(
                        Ec::InvalidParam,
                        _ts("The include path '", path, "' is in the bucket '",
                            bucket,
                            "', which is not in buckets: list it there, and in "
                            "the node's S3 connection in Settings > Agent "
                            "Connections"));
            }
        } else {
            // Step 2: a target's bucket, from its store path, which buckets
            // must list. The proxy grants the buckets the server reads from
            // the node's saved buckets, never this list, so adding the store
            // path's bucket here could not widen the grant: the first write
            // would be refused. Named here instead, before anything is sent
            // (R333)
            if (serviceConfig.storePath.empty())
                return APERR(Ec::InvalidParam, "Missing required store path");
            Text bucket = Path{serviceConfig.storePath[0]}.gen();
            if (!awsConfig.lists(bucket))
                return APERR(
                    Ec::InvalidParam,
                    _ts("The store path is in the bucket '", bucket,
                        "', which is not in buckets: list it there, and in "
                        "the node's S3 connection in Settings > Agent "
                        "Connections"));
        }

        auto res =
            serviceConfig.serviceConfig.lookupCheck<bool>("deleted", false);
        if (res.hasCcode()) return res.ccode();
        awsConfig.deleted = res.value();

        // The old endpoint key, when the server filled one: a string, or nothing
        const auto &pinned = serviceConfig.serviceConfig[StateKeyField];
        if (!pinned.isNull()) {
            if (!pinned.isString())
                return APERR(Ec::InvalidParam,
                             "stateKey is not the endpoint key the server "
                             "fills: remove it from the node's config");
            awsConfig.stateKey = pinned.asString();
        }

        if (!awsConfig.deleted && awsConfig.buckets.empty())
            return APERR(Ec::InvalidParam,
                         "No bucket is listed in buckets: list the buckets "
                         "the node reads, as its S3 connection grants them");

        // Done
        return {};
    }
};

//-------------------------------------------------------------------------
///  @details
///    The node's signer: it signs nothing. Each request carries the
///    node's label and the engine's token to the proxy, which checks them,
///    drops them and signs the request with the connection's key. No
///    Authorization, session token or signing date leaves the node, and
///    the body is never hashed (the proxy signs it unsigned, as given)
//-------------------------------------------------------------------------
class ProxySigner : public Aws::Client::AWSAuthSigner {
public:
    ProxySigner(Text label, Text token) noexcept
        : m_label(_mv(label)), m_token(_mv(token)) {}

    bool SignRequest(Aws::Http::HttpRequest &request) const override;
    bool PresignRequest(Aws::Http::HttpRequest &,
                        long long) const override {
        return false;
    }
    bool PresignRequest(Aws::Http::HttpRequest &, const char *,
                        long long) const override {
        return false;
    }
    bool PresignRequest(Aws::Http::HttpRequest &, const char *, const char *,
                        long long) const override {
        return false;
    }
    const char *GetName() const override { return Aws::Auth::SIGV4_SIGNER; }

private:
    /// <control>~<node>~<scopes>: not a secret
    Text m_label;

    /// The engine's per-launch token. Never logged
    Text m_token;
};

//-------------------------------------------------------------------------
///  @details
///    The client's executor (R396): each task the SDK hands its own
///    threads (an async call) runs with the binding that was current where
///    it was submitted, read at submit, so the proxy signer names that
///    request's binding on those threads too. The SDK's executor (the one
///    the client configuration made, or a default one) runs the task
//-------------------------------------------------------------------------
class BindingExecutor : public Aws::Utils::Threading::Executor {
public:
    explicit BindingExecutor(
        std::shared_ptr<Aws::Utils::Threading::Executor> inner) noexcept
        : m_inner(inner ? _mv(inner)
                        : Aws::MakeShared<
                              Aws::Utils::Threading::DefaultExecutor>(
                              "ObjectStoreClient")) {}

    /// The client waits here, as it shuts down, for the tasks it submitted:
    /// they run on the inner executor, so it is the one waited for
    void WaitUntilStopped() override { m_inner->WaitUntilStopped(); }

protected:
    bool SubmitToThread(std::function<void()> &&task) override {
        return m_inner->Submit(
            [binding = egress::currentBinding(), task = _mv(task)]() mutable {
                egress::BindingScope scope{_mv(binding)};
                task();
            });
    }

private:
    std::shared_ptr<Aws::Utils::Threading::Executor> m_inner;
};

//-------------------------------------------------------------------------
///  @details
///    Gives the client the proxy signer whatever signer an operation
///    names, and credentials that are empty, so nothing ever reads the
///    environment, a profile or the instance metadata service for keys
//-------------------------------------------------------------------------
class ProxySignerProvider : public Aws::Auth::AWSAuthSignerProvider {
public:
    explicit ProxySignerProvider(
        std::shared_ptr<Aws::Client::AWSAuthSigner> signer) noexcept
        : m_signer(_mv(signer)),
          m_credentials(
              Aws::MakeShared<Aws::Auth::AnonymousAWSCredentialsProvider>(
                  "ObjectStoreClient")) {}

    std::shared_ptr<Aws::Client::AWSAuthSigner> GetSigner(
        const Aws::String &) const override {
        return m_signer;
    }
    void AddSigner(std::shared_ptr<Aws::Client::AWSAuthSigner> &) override {}
    std::shared_ptr<Aws::Auth::AWSCredentialsProvider> GetCredentialsProvider()
        const override {
        return m_credentials;
    }

private:
    std::shared_ptr<Aws::Client::AWSAuthSigner> m_signer;
    std::shared_ptr<Aws::Auth::AWSCredentialsProvider> m_credentials;
};

//-------------------------------------------------------------------------
///  @details
///    An S3 client whose every request goes to the proxy through the
///    proxy signer: the SDK's client with its signer provider replaced
///    once it is built, before any request is made
//-------------------------------------------------------------------------
class ProxyS3Client : public Aws::S3::S3Client {
public:
    ProxyS3Client(const Aws::Client::ClientConfiguration &conf,
                  std::shared_ptr<Aws::Client::AWSAuthSigner> signer)
        : Aws::S3::S3Client(
              Aws::Auth::AWSCredentials{}, conf,
              Aws::Client::AWSAuthV4Signer::PayloadSigningPolicy::Never,
              false) {
        m_signerProvider = Aws::MakeShared<ProxySignerProvider>(
            "ObjectStoreClient", _mv(signer));
    }

protected:
    //-----------------------------------------------------------------
    /// @details
    ///		The error of a response. The proxy's own refusal (x-rr-proxy:
    ///		refused) is JSON, {"error": <code>, "message": <sentence>},
    ///		which S3's XML error reader cannot read: its code becomes the
    ///		error's name and its sentence the error's message, and it is
    ///		never retried. Any other error is the store's, as S3 writes it
    //-----------------------------------------------------------------
    Aws::Client::AWSError<Aws::Client::CoreErrors> BuildAWSError(
        const std::shared_ptr<Aws::Http::HttpResponse> &response)
        const override;
};

//-------------------------------------------------------------------------
/// @details
///		Whether an S3 error is the egress proxy's own refusal, never the
///		store's: the proxy marks each with x-rr-proxy
//-------------------------------------------------------------------------
template <typename Type>
inline bool refusedByProxy(const Aws::Client::AWSError<Type> &e) noexcept {
    const auto &headers = e.GetResponseHeaders();
    auto found = headers.find("x-rr-proxy");
    return found != headers.end() && found->second == "refused";
}

//-------------------------------------------------------------------------
// Handles converting AWS errors to our errors
//-------------------------------------------------------------------------
template <typename Type>
inline Error errorFromS3Error(std::shared_ptr<Aws::S3::S3Client> &client,
                              Location loc,
                              const Aws::Client::AWSError<Type> &e,
                              const Text bucketName = Text()) noexcept {
    // On error clear the client so we create a new one next time
    client.reset();

    Ec errorCode = Ec::RequestFailed;
    Text msg;

    // The egress proxy's own refusal names what the connection does not
    // grant (a bucket it does not list, an operation its rules refuse) or
    // why a key cannot be sent safely (R261: it climbs above its bucket
    // with "..", it holds an escaped NUL), never the store's error
    if (refusedByProxy(e)) {
        // Its sentence (its code when it gave none), as the proxy wrote it
        // (ProxyS3Client::BuildAWSError): worded as the Python nodes word
        // it (ai.egress.client.proxy_refusal), never the transport's text
        const Text code = e.GetExceptionName();
        Text detail = e.GetMessage().empty() ? code : Text{e.GetMessage()};

        // The connection's scope is the cause only when the proxy's code
        // says so: a request its rules refuse (request_not_allowed: a bucket
        // the connection does not list, an operation) or a scope it does not
        // grant. An unreachable or slow store, a refused destination, TLS or
        // a missing credential is the proxy's sentence alone, never a hint
        // that points at the bucket (R344 O16)
        const bool aboutScope =
            code == "request_not_allowed" || code == "scope_not_granted";

        // A store the proxy could not reach, or that did not answer in time,
        // was never refused: said so, with the proxy's cause (O16: a TLS
        // check, DNS, a refused connection, a timeout). A failed TLS check
        // names the connection's two fields that settle it (O7)
        if (code == "upstream_unreachable" || code == "upstream_timeout") {
            const bool tls = detail.find("TLS") != Text::npos;
            return APERRLL(
                ServiceObjectStore, Ec::RequestFailed, _location,
                _ts("The S3 store could not be reached through the egress "
                    "proxy (HTTP ",
                    _cast<int>(e.GetResponseCode()),
                    detail ? _ts(", ", detail) : Text{}, ")",
                    tls ? _ts(". For a store behind a private CA, give that "
                              "CA in its S3 connection's CA certificate "
                              "(optional) field in Settings > Agent "
                              "Connections; only for a self-signed store, "
                              "turn off Verify the store's certificate")
                        : Text{}));
        }

        return APERRLL(
            ServiceObjectStore, Ec::RequestFailed, _location,
            _ts("The egress proxy refused the request (HTTP ",
                _cast<int>(e.GetResponseCode()),
                detail ? _ts(", ", detail) : Text{}, ")",
                aboutScope
                    ? _ts(". The node reaches only what its S3 connection in "
                          "Settings > Agent Connections allows",
                          bucketName ? _ts(": check that it lists the bucket '",
                                           bucketName, "'")
                                     : Text{})
                    : Text{}));
    }

    // See https://docs.aws.amazon.com/AmazonS3/latest/API/ErrorResponses.html
    if (auto &exceptionName = e.GetExceptionName(); !exceptionName.empty()) {
        // Get the exception code
        msg = exceptionName;

        // If it is invalid range, change the error code
        if (exceptionName == "InvalidRange") errorCode = Ec::OutOfRange;

        if (exceptionName == "PermanentRedirect") {
            errorCode = Ec::RequestFailed;
        }

        // The store refused the signature the proxy made with the
        // connection's values: a wrong secret, or a region other than the
        // one the store checks, so both are named (R344 O3)
        if (exceptionName == "SignatureDoesNotMatch")
            msg =
                "SignatureDoesNotMatch (the store refused the signature: "
                "check the access key and secret of the node's S3 "
                "connection, and its region, which the store checks the "
                "signature against)";
    }

    // Add the message text
    if (e.GetExceptionName() == "PermanentRedirect") {
        msg = _fmt("Scanning path failed {}", bucketName);
    } else if (auto &message = e.GetMessage(); !message.empty()) {
        msg += _ts(": ", message);
    }

    // Create the error
    return APERRLL(ServiceObjectStore, errorCode, _location, _mv(msg));
}

template <typename Type>
inline Error monitorS3Warning(std::shared_ptr<Aws::S3::S3Client> &client,
                              Location loc,
                              const Aws::Client::AWSError<Type> &e) noexcept {
    Error ccode = errorFromS3Error(client, loc, e);

    MONERR(warning, ccode.code(), ccode.message());
    return ccode;
}

//-------------------------------------------------------------------------
// Declare the AWS options
//-------------------------------------------------------------------------
inline Aws::SDKOptions &AwsOptions() noexcept {
    static Aws::SDKOptions options;
    return options;
}

//-------------------------------------------------------------------------
// Global AWS init - done in store::init. The SDK's own log stops at Warn:
// its Debug and Trace lines write request headers, and every request
// carries the engine's token (x-rr-engine), which is never logged
//-------------------------------------------------------------------------
inline auto init() noexcept {
    Aws::InitAPI(AwsOptions());
    if (log::isLevelEnabled(Lvl::ServiceObjectStoreDetails)) {
        Aws::Utils::Logging::InitializeAWSLogging(
            Aws::MakeShared<Aws::Utils::Logging::DefaultLogSystem>(
                "ObjectStoreLogging", Aws::Utils::Logging::LogLevel::Warn,
                Aws::String((config::paths().log.parent() / "aws_").str())));
    }
}

//-------------------------------------------------------------------------
// Global AWS deinit - done in store::deinit
//-------------------------------------------------------------------------
inline auto deinit() noexcept {
    if (log::isLevelEnabled(Lvl::ServiceObjectStoreDetails))
        Aws::Utils::Logging::ShutdownAWSLogging();
    Aws::ShutdownAPI(AwsOptions());
}

//-------------------------------------------------------------------------
///  @details
///    Define the endpoint
//-------------------------------------------------------------------------
class IBaseEndpoint : public IServiceEndpoint {
public:
    using Config = IServiceConfig;
    using Parent = IServiceEndpoint;
    using Parent::Parent;
    using S3Object = Aws::S3::Model::Object;

    //-----------------------------------------------------------------
    ///  @details
    ///    Allow the filter instance to see our private data. We can
    ///    either make it public, or limit the scope to
    ///    IBaseInstance
    //-----------------------------------------------------------------
    friend IBaseInstance;

    //-----------------------------------------------------------------
    ///  @details
    ///    The trace flag for this component
    //-----------------------------------------------------------------
    _const auto LogLevel = Level;

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    IBaseEndpoint(const FactoryArgs &args, const TextView type) noexcept
        : Parent(args), m_type(type) {};
    virtual ~IBaseEndpoint() {};

    //-----------------------------------------------------------------
    // Public API
    //-----------------------------------------------------------------
    virtual Error beginEndpoint(OPEN_MODE openMode) noexcept override;
    virtual Error getConfigSubKey(Text &key) noexcept override;
    virtual Error validateConfig(bool syntaxOnly) noexcept override;
    virtual Error setConfig(const json::Value &jobConfig,
                            const json::Value &taskConfig,
                            const json::Value &serviceConfig) noexcept override;
    virtual Error scanObjects(Path &path,
                              const ScanAddObject &callback) noexcept override;
    virtual Error processEntry(const S3Object &s3Object, Entry &object,
                               const ScanAddObject &addObject) noexcept;
    virtual Error processBuckets(const ScanAddObject &callback) noexcept;

    void extractBucketAndKeyFromPath(TextView path, Text &bucket,
                                     Text &prefixOrKey) noexcept;
    template <class S3Request>
    S3Request makeRequest(TextView path) noexcept;
    template <class S3Request>
    S3Request makeRequest(const Url &url) noexcept;

    //-----------------------------------------------------------------
    ///  @details
    ///    Parsed configuration: the buckets the node reaches
    //-----------------------------------------------------------------
    AWSConfig m_storeConfig;

    //-----------------------------------------------------------------
    ///  @details
    ///    Type (protocol) set during construction
    //-----------------------------------------------------------------
    Text m_type;

protected:
    ErrorOr<SharedPtr<Aws::S3::S3Client>> getScanClient() noexcept;
    void resetScanClient() noexcept;

private:
    //-----------------------------------------------------------------
    ///  @details
    ///    Cached client shared by the scanner threads, reset on error
    ///    so the next scan re-connects
    //-----------------------------------------------------------------
    SharedPtr<Aws::S3::S3Client> m_scanClient;
    //-----------------------------------------------------------------
    /// The connection's own CA beside the engine's roots, for as long as
    /// the client built from it: the file goes when this does
    //-----------------------------------------------------------------
    egress::TrustBundle m_trust;
    mutable async::MutexLock m_scanClientLock;
};

//-------------------------------------------------------------------------
/// @details
///        Define the common class for this filter
//-------------------------------------------------------------------------
class IBaseGlobal : public IServiceFilterGlobal {
public:
    using Config = IServiceConfig;
    using Parent = IServiceFilterGlobal;
    using Parent::Parent;

    //-----------------------------------------------------------------
    ///  @details
    ///    Allow the filter instance to see our private data. We can
    ///    either make it public, or limit the scope to
    ///    IBaseInstance
    //-----------------------------------------------------------------
    friend IBaseInstance;

    //-----------------------------------------------------------------
    ///  @details
    ///    The trace flag for this component
    //-----------------------------------------------------------------
    _const auto LogLevel = Level;
};

//-------------------------------------------------------------------------
///  @details
///    Define the instance class for this filter
//-------------------------------------------------------------------------
class IBaseInstance : public IServiceFilterInstance {
public:
    using Config = IServiceConfig;
    using Parent = IServiceFilterInstance;

    //-----------------------------------------------------------------
    ///  @details
    ///    The trace flag for this component
    //-----------------------------------------------------------------
    _const auto LogLevel = Level;

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    IBaseInstance(const FactoryArgs &args) noexcept
        : Parent(args),
          endpoint((static_cast<IBaseEndpoint &>(*args.endpoint))),
          global((static_cast<IBaseGlobal &>(*args.global))) {};
    virtual ~IBaseInstance() {};

    //-----------------------------------------------------------------
    ///	@details
    ///		Marker for AWS related memory allocations
    //-----------------------------------------------------------------
    _const auto AllocTag = "ObjectStoreClient";

    //-----------------------------------------------------------------
    ///  @details
    ///    Number of ThreadTasks used to download the data from S3.
    //-----------------------------------------------------------------
    _const auto AwsThreadExecutorPoolSize = 25;

    //-----------------------------------------------------------------
    ///	@details
    ///		Default size of the single part at multipart upload
    //-----------------------------------------------------------------
    _const auto AwsDefaultPartSize = 8_mb;

    //-----------------------------------------------------------------
    ///	@details
    ///		Max number of parts at multipart upload
    //-----------------------------------------------------------------
    _const auto AwsMaxPartNumber = 10000;

    //-----------------------------------------------------------------
    // Public API
    //-----------------------------------------------------------------
    virtual Error beginFilterInstance() noexcept override;
    virtual Error removeObject(Entry &entry) noexcept override;
    virtual Error renderObject(ServicePipe &target,
                               Entry &object) noexcept override;
    virtual Error checkChanged(Entry &object) noexcept override;
    virtual Error getPermissions(Entry &entry) noexcept override;
    virtual ErrorOr<std::list<Text>> outputPermissions() noexcept override;

    ErrorOr<engine::perms::Rights> getRights(
        const Aws::S3::Model::Permission &permission) noexcept;
    Error mapId(TextView idStr, std::unordered_set<Text> &mappedIds) noexcept;

    Error ensureClient() noexcept;
    ErrorOr<bool> stat(Entry &entry) noexcept override;

    //-----------------------------------------------------------------
    /// @details
    ///		Public functions used for store
    //-----------------------------------------------------------------
    virtual Error open(Entry &entry) noexcept override;
    virtual Error writeTag(const TAG *pTag) noexcept override;
    virtual Error close() noexcept override;

    //-----------------------------------------------------------------
    ///  @details
    ///    Get a new AWS client, aimed at the egress proxy with the
    ///    node's credential
    //-----------------------------------------------------------------
    static ErrorOr<SharedPtr<Aws::S3::S3Client>> getClient(
        const IServiceConfig &config, egress::TrustBundle &trust) noexcept;

protected:
    //-----------------------------------------------------------------
    /// @details
    ///		Private functions used for store
    //-----------------------------------------------------------------
    Error processObjectStreamData(const TAG_OBJECT_STREAM_DATA *pTag) noexcept;
    Error uploadTargetObjectPart(bool latestPart) noexcept;

    //-----------------------------------------------------------------
    ///  @details
    ///    Private functions used to render the object
    //-----------------------------------------------------------------
    Error sendTagMetadata(ServicePipe &target,
                          TAG_OBJECT_METADATA::FLAGS metadataFlags,
                          Entry &object) noexcept;
    Error renderStandardFile(ServicePipe &target, Entry &object) noexcept;
    Error sendTagBeginStream(Aws::IOStream &fileStream, ServicePipe &target,
                             TAG *pTagBuffer, Entry &object) noexcept;
    Error sendTagEndStream(ServicePipe &target) noexcept override;
    Error sendTagMetadata(ServicePipe &target, Entry &object) noexcept;

    //
    Error setMetadata() noexcept;
    Error isObjectUpdateNeeded() noexcept;

private:
    //-----------------------------------------------------------------
    // Reference to the bound pipe
    //-----------------------------------------------------------------
    IBaseGlobal &global;

    //-----------------------------------------------------------------
    // Reference to the bound pipe
    //-----------------------------------------------------------------
    IBaseEndpoint &endpoint;

    //-----------------------------------------------------------------
    /// @details
    ///     client, gets reset on error for re-connect
    //-----------------------------------------------------------------
    std::shared_ptr<Aws::S3::S3Client> m_streamClient;
    //-----------------------------------------------------------------
    /// The connection's own CA beside the engine's roots, held for as
    /// long as the client built from it: the SDK reads the FILE on every
    /// request, so it must outlive m_streamClient, and the file goes when
    /// this does. The endpoint holds its own for the scan client
    //-----------------------------------------------------------------
    egress::TrustBundle m_trust;

    //-----------------------------------------------------------------
    /// @details
    ///     S3 upload id of the current target object
    //-----------------------------------------------------------------
    Text m_targetObjectUploadId;

    //-----------------------------------------------------------------
    /// @details
    ///     Part data of the current target object to upload.
    //-----------------------------------------------------------------
    memory::Data<Byte> m_targetObjectDataBuffer;

    //-----------------------------------------------------------------
    /// @details
    ///     Uploaded size of the current target object.
    //-----------------------------------------------------------------
    size_t m_targetObjectUploadSize = 0;

    //-----------------------------------------------------------------
    /// @details
    ///     Size of part of the current target object to upload.
    //-----------------------------------------------------------------
    size_t m_targetObjectUploadPartSize = 0;

    //-----------------------------------------------------------------
    /// @details
    ///     Collection of uploaded parts to complete upload.
    //-----------------------------------------------------------------
    Aws::S3::Model::CompletedMultipartUpload
        m_targetObjectCompletedMultipartUpload;

    //-----------------------------------------------------------------
    /// @details
    ///     Flag that indicates if the object should be updated
    //-----------------------------------------------------------------
    Error m_updateObject = {};

    struct ObjectGrants {
        Text granteeName;
        Aws::S3::Model::Type granteeType = Aws::S3::Model::Type::NOT_SET;
    };

    std::unordered_map<Text, struct ObjectGrants> m_granteesById;

    mutable async::MutexLock m_lock;
};

}  // namespace engine::store::filter::baseObjectStore
