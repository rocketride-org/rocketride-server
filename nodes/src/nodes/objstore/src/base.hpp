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
// Handles converting AWS errors to our errors
//-------------------------------------------------------------------------
template <typename Type>
inline Error errorFromS3Error(std::shared_ptr<Aws::S3::S3Client> &client,
                              Location loc,
                              const Aws::Client::AWSError<Type> &e,
                              const Text bucketName = Text()) noexcept {
    // On error clear the client so we create a new one next time
    client.reset();

    Text msg;

    //-----------------------------------------------------------------
    // THE CODE, FROM THE STATUS, for every failure that carries one.
    //
    // A refusal is 401 and 403, whether or not the store sent a body to
    // explain it: with one it is AccessDenied, InvalidAccessKeyId or
    // SignatureDoesNotMatch, which is the normal form of a refusal, and
    // without one (a HEAD's answer) there is nothing but the status.
    // Both are NoPermissions. Anything else the store answered is an
    // Exception - the code used to start at RequestFailed and only ever
    // become OutOfRange, so a 403 with a body read as "the request
    // failed", the same code an unreachable store gives
    //-----------------------------------------------------------------
    const auto statusOf = [](int status) {
        if (status == 401 || status == 403) return Ec::NoPermissions;
        return Ec::Exception;
    };
    Ec errorCode = statusOf(_cast<int>(e.GetResponseCode()));

    // NOTHING CAME BACK from the store: not a refusal, a connectivity
    // failure (the SDK makes no request, so there is no status). A private
    // CA the engine does not trust lands here, and it is the one cause a
    // person can act on, so it is named with the connection's two fields
    // and no value. The proxy used to report this as its own
    // upstream_unreachable with a sentence of its own; there is no proxy
    // now, so the store's silence is the whole of what is known.
    //
    // ANY status below the first real one says nothing came back: the SDK
    // leaves REQUEST_NOT_MADE (-1) on an error it never sent, and a
    // default-constructed one reads 0. Measured: a connection refused by a
    // closed port arrives as -1, which read as a status of its own and
    // gave the person "the store answered HTTP -1 with no response body"
    if (_cast<int>(e.GetResponseCode()) < 100) {
        const Text detail = Text{e.GetMessage()};
        // The advice is chosen BEFORE the macro: a preprocessor directive
        // cannot sit inside a macro's argument list
#if ROCKETRIDE_PLAT_WIN
        // WINDOWS: the connection's CA certificate field cannot be applied
        // by this SDK build (it verifies against the Windows certificate
        // store), so the advice is the one that works here
        const TextView advice =
            ". For a store behind a private CA, install that CA in the "
            "Windows certificate store for this engine: on Windows this "
            "node cannot use its S3 connection's CA certificate (optional) "
            "field. For a self-signed store, turn off Verify the store's "
            "certificate";
#else
        const TextView advice =
            ". For a store behind a private CA, give that CA in its S3 "
            "connection's CA certificate (optional) field in Settings > "
            "Agent Connections; only for a self-signed store, turn off "
            "Verify the store's certificate";
#endif
        return APERRLL(ServiceObjectStore, Ec::RequestFailed, _location,
                       _ts("The S3 store could not be reached",
                           detail ? _ts(" (", detail, ")") : Text{},
                           advice));
    }

    // A REFUSAL WITH NO BODY TO EXPLAIN IT. A HEAD's answer carries none,
    // so the store names neither a code nor a reason and the SDK's own
    // message is ": No response body." The proxy used to supply a sentence
    // in a header of its own; with it gone the node says what the status
    // means itself, rather than handing the person "request failed" and
    // nothing to act on. No second request is made to find out more
    if (e.GetExceptionName().empty()) {
        if (errorCode == Ec::NoPermissions)
            return APERRLL(ServiceObjectStore, Ec::NoPermissions, _location,
                           _ts("The store refused this request (HTTP ",
                               _cast<int>(e.GetResponseCode()),
                               "); check the connection's key and its "
                               "permissions on this bucket"));
        // Every status that reaches here is a real one: a code below the
        // first HTTP status returned above
        return APERRLL(ServiceObjectStore, errorCode, _location,
                       _ts("The store answered HTTP ",
                           _cast<int>(e.GetResponseCode()),
                           " with no response body"));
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

        // The store refused the signature the node made with the
        // connection's values: a wrong secret, or a region other than the
        // one the store checks, so both are named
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
// its Debug and Trace lines write request headers, and a request the node
// signs carries the connection's own access key id in its Authorization
// header, which is never logged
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

    //-----------------------------------------------------------------
    ///  @details
    ///		The bucket and the key a path names, AND THE CHECK that the
    ///		bucket is one this node lists. Every operation resolves a
    ///		bucket here - stat, read, write, remove, list, the multipart
    ///		parts, the tagging pair - so the check is made once, where a
    ///		bucket name comes into being, rather than at each caller.
    ///
    ///		It refuses rather than reports, because a bucket the node does
    ///		not list is one its connection was never asked to grant. The
    ///		proxy used to refuse such a request whatever made the entry;
    ///		with the proxy gone this is that line, and "no caller can do
    ///		it today" is a property of today's callers, not of the node
    ///	@param[in]	path
    ///		The path, the bucket first
    ///	@param[out]	bucket
    ///		The bucket it names
    ///	@param[out]	prefixOrKey
    ///		What follows the bucket
    //-----------------------------------------------------------------
    Error extractBucketAndKeyFromPath(TextView path, Text &bucket,
                                      Text &prefixOrKey) noexcept;
    template <class S3Request>
    ErrorOr<S3Request> makeRequest(TextView path) noexcept;
    template <class S3Request>
    ErrorOr<S3Request> makeRequest(const Url &url) noexcept;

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
        const IServiceConfig &config) noexcept;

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
