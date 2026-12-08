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
//	Declares the object for working with Azure blob storage.
//
//-----------------------------------------------------------------------------
#include "azure.hpp"

// The transport a CA bundle is trusted through: the platform's own
#if ROCKETRIDE_PLAT_WIN
#include <azure/core/http/win_http_transport.hpp>
#else
#include <azure/core/http/curl_transport.hpp>
#endif

namespace engine::store::filter::azure {

// Defined below, next to the rest of the PEM handling; clientOptions needs
// it on Windows, where the transport trusts certificate BODIES rather than
// a file
static std::vector<std::string> pemBodies(TextView text) noexcept;

//-------------------------------------------------------------------------
/// @details
///		Begins operations on this filter. Sets up commonly used members
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IFilterInstance::beginFilterInstance() noexcept {
    return Parent::beginFilterInstance();
}

//-------------------------------------------------------------------------
/// @details
///		Begins operations on this filter. Sets up commonly used members
///	@param[in]	openMode
///		Mode that endpoint is opened in
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IFilterEndpoint::beginEndpoint(OPEN_MODE openMode_) noexcept {
    LOGT("Creating {} endpoint", Type);

    Error ccode;

    if (ccode = Parent::beginEndpoint(openMode_)) return ccode;

    // Parse it and get the keys, bucket, etc
    if (ccode = BlobConfig::__fromJson(config, m_blobConfig)) return ccode;

    // Returns if processing "deleted" resource
    // Prevents connection to the deleted resource which might not be available
    // at all
    if (m_blobConfig.deleted) return {};

    // The connection, through the egress proxy: its URL, the label and the
    // engine's token. With none there is no client: never around the proxy.
    // A save or a pipeline validation opens the node in CONFIG mode, where
    // the server has resolved no credential and the engine may have no
    // proxy: it checks the settings only (validateConfig is syntax only)
    // and builds no client, so no request can leave
    if (openMode_ != OPEN_MODE::CONFIG) {
        // The connection's own fields, asked for from the server. CONFIG
        // mode (a save, a pipeline validation) asks nobody and builds no
        // client, so no request can leave
        auto fields = egress::credentialFields(config, "azure_blob"_tv);
        if (!fields) return fields.ccode();

        // Named serviceUrl rather than endpoint: the class has a member of
        // that name and warnings are errors in the nodes
        const Text serviceUrl = fields->lookup<Text>("endpoint", "");
        const Text account = fields->lookup<Text>("account", "");
        const Text accountKey = fields->lookup<Text>("accountKey", "");
        if (serviceUrl.empty() || account.empty() || accountKey.empty())
            return APERR(Ec::InvalidParam,
                         "This node's connection is missing its endpoint, "
                         "account or key");

        // Its own CA beside the engine's roots, held for as long as the
        // client built from it.
        //
        // DROPPED FIRST, every time. This object is reopened, and the
        // fields are read again on each open: a bundle kept from an
        // earlier open would otherwise still be trusted after the
        // connection stopped naming a CA, so the endpoint would go on
        // trusting an issuer the connection no longer lists. The file goes
        // with it
        m_trust = {};
        if (const Text ca = fields->lookup<Text>("caCertificate", "");
            !ca.empty() && egress::verifyCertificate(*fields)) {
            auto bundle = egress::TrustBundle::make(ca);
            if (!bundle) return bundle.ccode();
            m_trust = _mv(*bundle);
        }

        auto options = clientOptions(*fields, m_trust);
        if (!options) return options.ccode();

        // The provider's own address, signed with the connection's key
        if (ccode = callAndCatch(_location, "Creating the Blob client", [&]() {
                auto shared = std::make_shared<
                    Azure::Storage::StorageSharedKeyCredential>(
                    std::string{account}, std::string{accountKey});
                m_client.m_blobServiceClient =
                    std::make_shared<Azure::Storage::Blobs::BlobServiceClient>(
                        std::string{serviceUrl}, _mv(shared), *options);
            }))
            return ccode;
    }

    // Prefix the include and exclude paths with the account label, as
    // processPath reads them: /<account>/<container>/...
    {
        const auto applyAccount = localfcn(TextView sectionName) {
            LOGT("Prefixing {} with the account label {}", sectionName,
                 m_blobConfig.account);

            auto &paths = config.serviceConfig[sectionName];
            for (auto &path : paths) {
                // A path string (the server's form) becomes {path} in
                // place, so every later reader sees an object
                path = ap::file::Selections::selectionItem(path);
                path["path"] =
                    _tj(m_blobConfig.account + "/" + path["path"].asString());
            }
        };

        applyAccount("include"_tv);
        applyAccount("exclude"_tv);
    }

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Adds the label and the engine's token to every request, which go
///		to the proxy's /h/azure_blob prefix only (the client's one base
///		URL): the proxy writes x-ms-date and the Shared Key signature. The
///		token is never logged: the SDK's log policy names only the
///		headers it allows, and these are not among them
//-------------------------------------------------------------------------
class EgressHeaders final : public Azure::Core::Http::Policies::HttpPolicy {
public:
    EgressHeaders(Text label, Text token) noexcept
        : m_label(_mv(label)), m_token(_mv(token)) {}

    std::unique_ptr<Azure::Core::Http::RawResponse> Send(
        Azure::Core::Http::Request &request,
        Azure::Core::Http::Policies::NextHttpPolicy next,
        const Azure::Core::Context &context) const override {
        request.SetHeader(egress::CredentialHeader, m_label);
        request.SetHeader(egress::EngineHeader, m_token);

        // The binding the request is made for, read as it is sent (R396):
        // the one current on this thread; NoBinding for engine-level work,
        // so the request always names a binding part (it is hooked)
        request.SetHeader(egress::BindingHeader, egress::sentBinding());
        auto response = next.Send(request, context);

        // A failure the SDK cannot read as a storage error must not become
        // another exception: a HEAD's failure has no body to parse at all.
        // Read as plain text, the SDK raises a StorageException with the
        // status and headers intact, which providerNotFound and
        // requestError classify by the status alone.
        //
        // It used to catch the PROXY's refusals here too - JSON of its own
        // shape ({error, message}, which the SDK read as {error: {code}}) -
        // and there is no proxy now, so an empty body is the whole of it
        if (response && static_cast<int>(response->GetStatusCode()) >= 300 &&
            response->GetBody().empty())
            response->SetHeader("Content-Type", "text/plain");
        return response;
    }

    std::unique_ptr<Azure::Core::Http::Policies::HttpPolicy> Clone()
        const override {
        return std::make_unique<EgressHeaders>(*this);
    }

private:
    Text m_label;
    Text m_token;
};

//-------------------------------------------------------------------------
/// @details
///		Every certificate of a PEM bundle: the blocks as PEM text (the form
///		libcurl's CURLOPT_CAINFO_BLOB takes) and each one's base64 body (the
///		form WinHTTP's expected roots take). A bundle of several is normal
///		(a chain, or more than one root), so each is trusted; one with no
///		block, or a block with no body, is refused, since it would set no
///		root at all and the client would trust the system's roots in place
///		of the proxy's CA (R344 A11)
///	@param[in]	path
///		The CA bundle's path

//-------------------------------------------------------------------------
/// @details
///		The Blob client's options for the proxy: the egress headers on
///		every request, every proxy off (so libcurl ignores the engine's
///		HTTPS_PROXY: the server's own proxy, inherited, until E8 (R77)
///		points it at the CONNECT listener), TLS
///		verification on (the SDK's default, never turned off) with the
///		proxy's CA under k8s, and a retry policy that never retries the
///		proxy's 400 or 403 refusal
///	@param[in]	credential
///		The node's credential
//-------------------------------------------------------------------------
ErrorOr<Azure::Storage::Blobs::BlobClientOptions>
IFilterEndpoint::clientOptions(const json::Value &fields,
                              const egress::TrustBundle &trust) noexcept {
    using Azure::Core::Http::HttpStatusCode;

    Azure::Storage::Blobs::BlobClientOptions options;

    // MUST (E5): an empty proxy disables every proxy, the environment's
    // included, on libcurl and WinHTTP alike. The node talks to the
    // provider itself, so nothing is meant to sit in between
    options.Transport.HttpProxy = std::string{};

    // Verification off is the connection's own instruction (a test
    // instance, an emulator), and the STRONGER one: the form does not
    // forbid naming a CA beside it, and a CA is ignored when nothing is
    // checked at all. One line per client build, naming the type and never
    // the endpoint or a field value
    const bool verify = egress::verifyCertificate(fields);
    // What "off" means differs by platform, and the line says which rather
    // than leaving it to be discovered. The choice is made OUTSIDE the LOG
    // macro: a preprocessor directive cannot sit inside its argument list
    if (!verify) {
#if ROCKETRIDE_PLAT_WIN
        LOG(Always, "This connection's certificate verification is OFF for "
                    "an azure_blob endpoint: its traffic can be intercepted. "
                    "The issuer and the host name go unchecked; the "
                    "certificate's VALIDITY DATES are still checked, which "
                    "this transport cannot turn off, so an expired "
                    "certificate still fails");
#else
        LOG(Always, "This connection's certificate verification is OFF for "
                    "an azure_blob endpoint: its traffic can be intercepted. "
                    "The certificate goes unchecked; the HOST NAME is still "
                    "checked, which this transport cannot turn off, so an "
                    "endpoint whose certificate does not name the address "
                    "used to reach it still fails");
#endif
    }


    // A transport of its own takes no TransportOptions beside it
    // (azure-core aborts, transport_policy.cpp), so its proxy setting is
    // the transport's own
    if (!verify || trust) {
        options.Transport.HttpProxy.Reset();
#if ROCKETRIDE_PLAT_WIN
        Azure::Core::Http::WinHttpTransportOptions transport;
        if (!verify) {
            transport.IgnoreUnknownCertificateAuthority = true;
            transport.IgnoreInvalidCertificateCommonName = true;
        } else {
            // WINDOWS: the usual roots are the OS store, which cannot be
            // read into a PEM, so this trusts the engine's roots plus the
            // connection's certificate and not the store. Accepted (D93);
            // hosted engines are Linux
            auto bundle = file::fetchString(trust.path());
            if (!bundle) return bundle.ccode();
            transport.ExpectedTlsRootCertificates =
                pemBodies(_cast<TextView>(*bundle));
            if (transport.ExpectedTlsRootCertificates.empty())
                return APERR(Ec::InvalidParam,
                             "This connection's CA certificate could not be "
                             "read, so nothing would be trusted");
        }
        options.Transport.Transport =
            std::make_shared<Azure::Core::Http::WinHttpTransport>(transport);
#else
        Azure::Core::Http::CurlTransportOptions transport;
        transport.Proxy = std::string{};
        transport.SslVerifyPeer = verify;
        // WHAT "OFF" DOES AND DOES NOT DO HERE, because the two platforms
        // differ and the difference is not ours to remove. SslVerifyPeer is
        // the only switch this transport has: the SDK maps it to
        // CURLOPT_SSL_VERIFYPEER alone, and exposes nothing for
        // CURLOPT_SSL_VERIFYHOST, so the HOSTNAME is still checked with
        // verification off. An endpoint whose certificate does not name the
        // address used to reach it therefore still fails - an emulator on
        // 127.0.0.1 with a certificate naming only localhost, say. The
        // Windows transport above turns both off, because WinHTTP offers
        // both switches. Said here rather than left to be discovered: the
        // fix would be a transport of our own holding the curl handle, and
        // that is not worth owning for an emulator's convenience
        //
        // The bundle is the engine's roots WITH this certificate added, so
        // CAInfo is the whole trust set rather than a pinned one
        if (verify) transport.CAInfo = trust.path().gen();
        options.Transport.Transport =
            std::make_shared<Azure::Core::Http::CurlTransport>(transport);
#endif
    }

    // A connection's own CA is the certificate TEXT, and the form promises
    // it is trusted BESIDE the usual roots rather than instead of them.
    // ExpectedTlsRootCertificates PINS to what it is given, which is a
    // different promise, so this is refused rather than guessed
    // The SDK's own retries, named here so a refusal is never among them:
    // a 400 or 403 from the provider is final, so it fails at once
    options.Retry.MaxRetries = 3;
    options.Retry.StatusCodes = {
        HttpStatusCode::RequestTimeout,      HttpStatusCode::TooManyRequests,
        HttpStatusCode::InternalServerError, HttpStatusCode::BadGateway,
        HttpStatusCode::ServiceUnavailable,  HttpStatusCode::GatewayTimeout};
    return options;
}

//-------------------------------------------------------------------------
/// @details
///		The base64 bodies of every certificate in a PEM text, which is
///		what the WinHTTP transport trusts (ExpectedTlsRootCertificates).
///		A block with no end line is a damaged bundle, and takes the whole
///		bundle with it rather than trusting the certificates before it: a
///		trust set cut short is worse than none
///	@param[in]	text
///		The PEM text, one or more certificates
//-------------------------------------------------------------------------
static std::vector<std::string> pemBodies(TextView text) noexcept {
    const std::string Begin = "-----BEGIN CERTIFICATE-----";
    const std::string End = "-----END CERTIFICATE-----";
    const std::string pem{text.data(), text.size()};

    std::vector<std::string> bodies;
    for (auto begin = pem.find(Begin); begin != std::string::npos;
         begin = pem.find(Begin, begin + Begin.size())) {
        const auto end = pem.find(End, begin);
        if (end == std::string::npos) return {};

        std::string body;
        for (auto at = begin + Begin.size(); at < end; ++at)
            if (!std::isspace((unsigned char)pem[at])) body += pem[at];
        if (body.empty()) return {};
        bodies.push_back(_mv(body));
    }
    return bodies;
}

//-------------------------------------------------------------------------
/// @details
///		Whether a failed request says the blob itself is gone. Azure names
///		a 404's cause in x-ms-error-code, a HEAD's included (the SDK reads
///		it into ErrorCode): BlobNotFound is the blob gone, ContainerNotFound
///		(or any other code) is not. A 404 with no code is decided by the
///		container: one GetProperties per container for the endpoint's
///		life, cached, and only a container that answered is there. Any
///		doubt reads as not gone, so the caller reports an error
///	@param[in]	failure
///		The SDK's exception
///	@param[in]	container
///		The blob's container
//-------------------------------------------------------------------------
bool IFilterEndpoint::blobGone(
    const Azure::Core::RequestFailedException &failure,
    const Azure::Storage::Blobs::BlobContainerClient &container) noexcept {
    // The storage account's own 404, never the proxy's
    if (!providerNotFound(failure)) return false;

    // Its code, when it gave one
    if (failure.ErrorCode == "BlobNotFound") return true;
    if (!failure.ErrorCode.empty()) return false;

    // No code: the blob is gone only if its container is there
    std::string key;
    try {
        key = container.GetUrl();
    } catch (...) {
        return false;
    }
    {
        auto lock = m_lock.lock();
        auto known = m_containerThere.find(key);
        if (known != m_containerThere.end()) return known->second;
    }

    bool there = false;
    bool decided = false;
    try {
        // GET /<container>?restype=container: the azure_blob type allows a
        // listed container's GET and HEAD with restype=container
        container.GetProperties();
        there = decided = true;
    } catch (const Azure::Core::RequestFailedException &probe) {
        // Only the account's own 404 decides the container is not there; a
        // refusal or a failure decides nothing, and is asked again
        decided = providerNotFound(probe);
    } catch (...) {
    }

    if (decided) {
        auto lock = m_lock.lock();
        m_containerThere[key] = there;
    }
    return there;
}

//-----------------------------------------------------------------
/// @details
///		Make static, finalized configs
//-----------------------------------------------------------------
Error IFilterEndpoint::getConfigSubKey(Text &key) noexcept {
    // A converted node keeps its old key (O14/A9), as the old node made it
    // (blob.cpp:102-109 @ a4a7e1e2c2): the account name and endpoint suffix
    // the server passed, and a target's store path after them. Every object
    // URL stays what it was
    if (m_blobConfig.stateKey) {
        if (config.serviceMode == SERVICE_MODE::SOURCE)
            key = m_blobConfig.stateKey;
        else
            key = _ts(m_blobConfig.stateKey, "/", config.storePath);
        return {};
    }

    // The account label and the node the credential names: the account
    // and its endpoint suffix are the connection's now, which the engine
    // never sees, so two nodes on one label still key two endpoints. Not
    // the whole label: its control part is a new id for every control, and
    // would re-key the endpoint on every start
    key = m_blobConfig.account;
    if (m_blobConfig.credentialNode)
        key = _ts(key, "/", m_blobConfig.credentialNode);
    if (config.serviceMode != SERVICE_MODE::SOURCE)
        key = _ts(key, "/", config.storePath);
    return {};
}

//-----------------------------------------------------------------
/// @details
///		This function is called as one of the last steps in
///     construction of the endpoint. We will use it to parse
///     the azure information
///	@param[in]	jobConfig
///		The full job config
///	@param[in]	taskConfig
///		The task info
///	@param[in]	serviceConfig
///		The service config
///	@returns
///		Error
//-----------------------------------------------------------------
Error IFilterEndpoint::setConfig(const json::Value &jobConfig,
                                 const json::Value &taskConfig,
                                 const json::Value &serviceConfig) noexcept {
    // Let the parent decode everything first
    if (auto ccode = Parent::setConfig(jobConfig, taskConfig, serviceConfig))
        return ccode;

    // Then parse the bucket out
    if (auto ccode = BlobConfig::__fromJson(config, m_blobConfig)) return ccode;
    return {};
}

//-----------------------------------------------------------------
/// Update client and return path info
//-----------------------------------------------------------------
ErrorOr<Path> IFilterEndpoint::processPath(
    PATH_PROCESSING_TYPE type, const Path &path,
    std::shared_ptr<Azure::Storage::Blobs::BlobContainerClient>
        &blobContainerClient) noexcept {
    // Format is: /<account name>/<container name>/path
    if (type == PATH_PROCESSING_TYPE::ACCOUNT_AND_CONTAINER &&
        path.count() <
            _cast<size_t>(PATH_PROCESSING_TYPE::ACCOUNT_AND_CONTAINER)) {
        MONERR(error, Ec::InvalidParam,
               "Expecting Azure account name and container name in the path");
        return APERR(
            Ec::InvalidParam,
            "Expecting Azure account name and container name in the path");
    }
    // Format is: /<container name>/path
    if (type == PATH_PROCESSING_TYPE::CONTAINER_ONLY &&
        path.count() < _cast<size_t>(PATH_PROCESSING_TYPE::CONTAINER_ONLY)) {
        MONERR(error, Ec::InvalidParam,
               "Expecting Azure container name in the path");
        return APERR(Ec::InvalidParam,
                     "Expecting Azure container name in the path");
    }
    // An object path names this node's account label first
    if (type == PATH_PROCESSING_TYPE::ACCOUNT_AND_CONTAINER &&
        Text(path[0]) != m_blobConfig.account) {
        MONERR(error, Ec::InvalidParam,
               "The path does not start with this node's account label");
        return APERR(Ec::InvalidParam,
                     "The path does not start with this node's account label");
    }

    // container is in first/second position, everything else is a path
    auto containerName = path[_cast<uint32_t>(type) - 1];

    // Only a container the node lists: a request for any other would ask
    // the proxy for access its connection was never asked to allow, so it
    // never leaves
    if (!m_blobConfig.lists(Text(containerName))) {
        MONERR(error, Ec::InvalidParam,
               "The container is not one this node lists:", containerName);
        return APERR(
            Ec::InvalidParam,
            "The container is not one this node lists:", containerName);
    }

    if (!m_client.m_blobServiceClient)
        return APERR(Ec::InvalidParam, "The Blob client is not created");

    Error ccode = callAndCatch(_location, "Processing path", [&]() -> Error {
        LOGT("Checking existence of Azure object '{}'", containerName);

        blobContainerClient.reset(
            new Azure::Storage::Blobs::BlobContainerClient(
                m_client.m_blobServiceClient->GetBlobContainerClient(
                    Text(containerName))));

        return {};
    });

    if (ccode) {
        MONERR(
            error, Ec::InvalidParam,
            "Invalid container name (check Azure credentials):", containerName);
        return APERR(Ec::InvalidParam,
                     "Invalid container name  (check Azure credentials):",
                     containerName);
    }

    return path.subpth(_cast<uint32_t>(type));
}

ErrorOr<const Azure::Storage::Blobs::Models::BlobContainerAccessPolicy>
IFilterEndpoint::getAccessPolicy(Path &path) noexcept {
    std::shared_ptr<Azure::Storage::Blobs::BlobContainerClient>
        blobContainerClient;
    auto errorOr = processPath(PATH_PROCESSING_TYPE::ACCOUNT_AND_CONTAINER,
                               path, blobContainerClient);
    if (errorOr.hasCcode()) return errorOr.ccode();
    Path container = errorOr.value();
    auto permission = m_accessPolicies.find(Text(path.at(1)));
    if (permission != m_accessPolicies.end()) return permission->second;

    auto lock = m_lock.lock();
    permission = m_accessPolicies.find(Text(path.at(1)));
    if (permission != m_accessPolicies.end()) return permission->second;

    Azure::Storage::Blobs::Models::BlobContainerAccessPolicy permsValue;

    Error ccode = callAndCatch(_location, "get AccessPolicy", [&]() -> Error {
        LOGT("Checking Policty of Azure object '{}'", path);

        auto perms = blobContainerClient->GetAccessPolicy();
        permsValue = perms.Value;
        return {};
    });

    if (ccode) {
        MONERR(error, Ec::Error, "Permissions are not found", path);
        return {};
    }
    m_accessPolicies.insert(std::make_pair(Text(path.at(1)), permsValue));
    return permsValue;
}

}  // namespace engine::store::filter::azure