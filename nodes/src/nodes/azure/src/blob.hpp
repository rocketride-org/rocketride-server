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
#pragma once

// The azure SDK, which used to come in through the infra PCH
#include <azure/storage/blobs.hpp>
#include <azure/core/http/policies/policy.hpp>

namespace rocketride::store::filter::azure {
//-------------------------------------------------------------------------
/// @details
///		Declare our factory info
//-------------------------------------------------------------------------
inline constexpr auto Type = "rocketride.azure"_itv;

//-------------------------------------------------------------------------
///	@details
///		The trace flag for this filter
//-------------------------------------------------------------------------
inline constexpr auto Level = Lvl::ServiceAzureBlob;

//-------------------------------------------------------------------------
/// @details
///		Define the Azure path processing type
//-------------------------------------------------------------------------
APUTIL_DEFINE_ENUM(PATH_PROCESSING_TYPE, 0, 3, NONE = _begin, CONTAINER_ONLY,
                   ACCOUNT_AND_CONTAINER);

//-------------------------------------------------------------------------
// Define our configuration info
//-------------------------------------------------------------------------
struct BlobConfig {
    /// The label this node's object paths start with, as in
    /// /<account>/<container>/path. Not a credential and never sent: the
    /// storage account, its endpoint and key are the azure_blob
    /// connection's, which the proxy signs with
    Text account;

    /// The containers this node reaches: its credential scope, which the
    /// connection must allow. Every path names one of them first
    std::vector<Text> containers;

    bool deleted = false;

    /// The id of the node the credential names (its label's account part):
    /// with the account label, the endpoint's key. Empty before the server
    /// resolved a credential (a save-time validation)
    Text credentialNode;

    /// The old endpoint key a converted node keeps (O14/A9), as the server
    /// passed it: the old account name, "/", its endpoint suffix. Empty when
    /// the node was never converted, or its connection is for another account
    Text stateKey;

    //---------------------------------------------------------------------
    /// @details
    ///		Whether a container is one of the account's system containers:
    ///		$root (the account's default), $web (a static website) and
    ///		$logs (the service's own logs). The node read them before E5;
    ///		a connection allows them by name like any other, and the proxy
    ///		judges them as the SDK sends them, $web or %24web (R344 group 6,
    ///		replacing R334's refusal)
    ///	@param[in]	container
    ///		The container's name
    //---------------------------------------------------------------------
    static bool isSystemContainer(TextView container) noexcept {
        return container == "$root" || container == "$web" ||
               container == "$logs";
    }

    //---------------------------------------------------------------------
    /// @details
    ///		Why an account label is not in the storage account's form (3 to
    ///		24 lowercase letters and digits), or empty when it is
    ///	@param[in]	account
    ///		The label
    //---------------------------------------------------------------------
    static Text accountProblem(TextView account) noexcept {
        if (account.size() < 3 || account.size() > 24)
            return "The account label must be 3 to 24 characters";
        for (auto chr : account)
            if (!((chr >= 'a' && chr <= 'z') || (chr >= '0' && chr <= '9')))
                return "The account label can only contain lowercase a-z or "
                       "a number";
        return {};
    }

    //---------------------------------------------------------------------
    /// @details
    ///		Why a container name is not one Azure takes (3 to 63 lowercase
    ///		letters, digits and single hyphens, starting and ending with a
    ///		letter or digit, or a system container's), or empty when it is
    ///	@param[in]	container
    ///		The container's name
    //---------------------------------------------------------------------
    static Text containerProblem(TextView container) noexcept {
        const auto lowerCaseOrNum = [](char chr) {
            return (chr >= 'a' && chr <= 'z') || (chr >= '0' && chr <= '9');
        };

        if (isSystemContainer(container)) return {};

        if (container.size() < 3)
            return "Container name must be at least 3 characters";
        if (container.size() > 63)
            return "Container name must be at most 63 characters";

        // Name must start or end with a lowercase letter or a number
        if (!lowerCaseOrNum(container.front()) ||
            !lowerCaseOrNum(container.back()))
            return "Container name must start and end with a lowercase "
                   "letter or number";

        // Only lowercase letters, numbers or a '-' followed by a letter or a
        // number
        for (size_t i = 0; i < container.size(); ++i) {
            if (lowerCaseOrNum(container[i])) continue;
            if (container[i] != '-')
                return "Container name can only contain lowercase a-z, a "
                       "hyphen or a number";
            if (i + 1 >= container.size() || !lowerCaseOrNum(container[i + 1]))
                return "Container name can only contain a hyphen followed by "
                       "letter or number";
        }
        return {};
    }

    //---------------------------------------------------------------------
    /// @details
    ///		Whether a container is one this node lists
    ///	@param[in]	container
    ///		The container's name
    //---------------------------------------------------------------------
    bool lists(TextView container) const noexcept {
        for (const auto &listed : containers)
            if (TextView{listed} == container) return true;
        return false;
    }

    //---------------------------------------------------------------------
    /// @details
    ///		Parse the service information from the given json
    ///	@param[in]	serviceConfig
    ///		json to parse from
    ///	@param[out]	blobConfig
    ///		configuration object to set
    ///	@returns
    //---------------------------------------------------------------------
    static Error __fromJson(IServiceConfig &serviceConfig,
                            BlobConfig &blobConfig) noexcept {
        blobConfig = {};

        auto res =
            serviceConfig.serviceConfig.lookupCheck<bool>("deleted", false);
        if (res.hasCcode()) return res.ccode();
        blobConfig.deleted = res.value();

        // Step 1: the account label, which the paths start with
        if (auto ccode = serviceConfig.parameters.lookupAssign(
                "account", blobConfig.account))
            return ccode;
        if (!blobConfig.account)
            return APERR(Ec::InvalidParam,
                         "Missing the account label this node's paths start "
                         "with");
        if (auto problem = accountProblem(blobConfig.account); !problem.empty())
            return APERR(Ec::InvalidParam, problem);

        // The node the credential names, for the endpoint's key
        const json::Value &service = serviceConfig.serviceConfig;
        const auto &credential = service[egress::CredentialKey];
        if (credential.isObject() && credential["node"].isString())
            blobConfig.credentialNode = credential["node"].asString();

        // The old endpoint key, when the server passed one: a string, or nothing
        const auto &pinned = service["stateKey"];
        if (!pinned.isNull()) {
            if (!pinned.isString())
                return APERR(Ec::InvalidParam,
                             "stateKey is not the endpoint key the server "
                             "passes: remove it from the node's config");
            blobConfig.stateKey = pinned.asString();
        }

        // Step 2: the containers, each a name Azure takes (no path, pattern,
        // dot segment or escape: none is a container a connection allows)
        const auto &listed = service["containers"];
        if (!listed.isNull() && !listed.isArray())
            return APERR(Ec::InvalidParam, "containers is not a list");
        for (const auto &item : listed) {
            if (!item.isString())
                return APERR(Ec::InvalidParam,
                             "containers holds a value that is not a name");
            Text container = item.asString();
            if (auto problem = containerProblem(container); !problem.empty())
                return APERR(Ec::InvalidParam, problem, container);
            if (!blobConfig.lists(container))
                blobConfig.containers.push_back(std::move(container));
        }

        // A deleted resource is never reached: nothing more to check
        if (blobConfig.deleted) return {};

        // A target's store path names the container it writes: with none
        // listed, that one is named, so the person knows what to add (a pipe
        // converted from one that wrote with no include paths lists none)
        if (blobConfig.containers.empty() &&
            serviceConfig.serviceMode == SERVICE_MODE::TARGET &&
            !serviceConfig.storePath.empty()) {
            const Text container = Path{serviceConfig.storePath.front()}[0];
            return APERR(
                Ec::InvalidParam,
                _ts("The store path writes into the container '", container,
                    "', which containers does not list: list it "
                    "there, and in the node's Azure Blob Storage "
                    "connection in Settings > Agent Connections"));
        }
        if (blobConfig.containers.empty())
            return APERR(Ec::InvalidParam,
                         "Missing the containers this node reaches (its "
                         "connection must allow each)");

        // Step 3: every path starts with a container the node lists, so no
        // request leaves for one its connection was never asked to allow
        const auto checkPath = localfcn(TextView path)->Error {
            if (path.empty()) return {};
            Path within{path};
            Text container = within[0];
            if (rocketride::glob::containsWildcard(container))
                return APERR(
                    Ec::InvalidParam,
                    "A path names its container, not a pattern:", path);
            if (!blobConfig.lists(container))
                return APERR(Ec::InvalidParam, "The path", path,
                             "starts with the container", container,
                             "which containers does not list");
            return {};
        };
        if (serviceConfig.serviceMode == SERVICE_MODE::SOURCE) {
            for (const auto &item : service["include"]) {
                // A path string (the server's form) or {path} (older pipes)
                const auto include = rocketride::file::Selections::selectionItem(item);
                Text path;
                if (auto ccode = include.lookupAssign("path", path))
                    return ccode;
                if (auto ccode = checkPath(path)) return ccode;
            }
        } else if (serviceConfig.serviceMode == SERVICE_MODE::TARGET) {
            // storePath[0] is the container written to
            if (!serviceConfig.storePath.empty()) {
                Path container{serviceConfig.storePath.front()};
                if (auto ccode = checkPath(container.gen())) return ccode;
            }
        }

        // Done
        return {};
    }
};

//-------------------------------------------------------------------------
/// @details
///		Defines the blob client used to store connection options
//-------------------------------------------------------------------------
struct BlobClient {
    BlobClient() : m_blobContainerClient() {};
    ~BlobClient() { m_blobContainerClient.reset(); }
    std::shared_ptr<Azure::Storage::Blobs::BlobServiceClient>
        m_blobServiceClient;
    std::shared_ptr<Azure::Storage::Blobs::BlobContainerClient>
        m_blobContainerClient;
    std::shared_ptr<Azure::Storage::Blobs::BlockBlobClient> m_blobBlockClient;

    //-----------------------------------------------------------------
    /// The connection's own CA beside the engine's roots, as a HANDLE
    /// every client built from it keeps a copy of. Not a slot that is
    /// cleared: a rebuild takes a new handle, and the old file lives
    /// while any client built from it does
    //-----------------------------------------------------------------
    std::shared_ptr<egress::TrustBundle> m_trust;
};

//-------------------------------------------------------------------------
/// @details
///		A CLIENT THAT OWNS THE TRUST FILE it verifies against. The SDK
///		reads the CA file when a transfer needs it rather than at build,
///		and the bundle's destructor unlinks it, so the file has to
///		outlive the last holder of THIS client - a container client handed
///		to an instance, say, which goes on being used after the endpoint
///		is reopened.
///
///		An aliasing shared_ptr does it: every copy keeps the pair alive,
///		so the file goes when the last user of this client does, and a
///		later build cannot delete it underneath one still in use
///	@param[in]	client
///		The client, freshly made; ownership passes here
///	@param[in]	trust
///		The bundle to tie to it, null when the connection names no CA
//-------------------------------------------------------------------------
template <class Client>
inline std::shared_ptr<Client> ownTrust(
    Client *client, std::shared_ptr<egress::TrustBundle> trust) noexcept {
    std::shared_ptr<Client> held{client};
    if (!trust) return held;

    auto pair = std::make_shared<
        std::pair<std::shared_ptr<Client>,
                  std::shared_ptr<egress::TrustBundle>>>(std::move(held),
                                                         std::move(trust));
    return std::shared_ptr<Client>(pair, pair->first.get());
}

class IFilterInstance;

//-------------------------------------------------------------------------
/// @details
///		Define the endpoint
//-------------------------------------------------------------------------
class IFilterEndpoint : public IServiceEndpoint {
public:
    using Config = IServiceConfig;
    using Parent = IServiceEndpoint;
    using Parent::Parent;

    //-----------------------------------------------------------------
    ///	@details
    ///	    Allow the filter instance to see our private data. We can
    ///	    either make it public, or limit the scope to
    ///	    IFilterInstance
    ///     Generally, access to processPath is needed
    ///
    //-----------------------------------------------------------------
    friend IFilterInstance;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Level;

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    IFilterEndpoint(const FactoryArgs &args) noexcept
        : Parent(args), m_client() {};
    virtual ~IFilterEndpoint() {};

    //-----------------------------------------------------------------
    /// @details
    ///		Declare our factory info
    //-----------------------------------------------------------------
    static constexpr auto Factory = Factory::makeFactory<IFilterEndpoint, Parent>(Type);

    //-----------------------------------------------------------------
    /// Get blob configuration info
    //-----------------------------------------------------------------
    const BlobConfig &getBlobConfig() const noexcept { return m_blobConfig; }
    //-----------------------------------------------------------------
    /// Get client info
    //-----------------------------------------------------------------
    const std::shared_ptr<Azure::Storage::Blobs::BlobServiceClient> getClient()
        const noexcept {
        return m_client.m_blobServiceClient;
    }

    //-----------------------------------------------------------------
    /// The trust bundle this endpoint's clients were built with, to tie
    /// to a client an instance builds for itself (a block blob client)
    //-----------------------------------------------------------------
    const std::shared_ptr<egress::TrustBundle> &getTrust() const noexcept {
        return m_client.m_trust;
    }

    //-----------------------------------------------------------------
    /// Whether a failed request says the blob itself is gone (and only
    /// that is a deletion): a 404 from the storage account, not the
    /// proxy, whose error code is BlobNotFound, or that carries no code
    /// while its container is there. A missing container (a deleted,
    /// renamed or mistyped one: ContainerNotFound) is an error, or every
    /// blob in it would read as deleted
    //-----------------------------------------------------------------
    bool blobGone(
        const Azure::Core::RequestFailedException &failure,
        const Azure::Storage::Blobs::BlobContainerClient &container) noexcept;

    //-----------------------------------------------------------------
    /// Request Policies
    //-----------------------------------------------------------------
    ErrorOr<const Azure::Storage::Blobs::Models::BlobContainerAccessPolicy>
    getAccessPolicy(Path &path) noexcept;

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

private:
    inline void setupSslOptions() noexcept(false);

    //-----------------------------------------------------------------
    /// The Blob client's options, from the connection's own fields: its
    /// CA certificate when it names one, and whether to verify at all
    //-----------------------------------------------------------------
    static ErrorOr<Azure::Storage::Blobs::BlobClientOptions> clientOptions(
        const json::Value &fields,
        const std::optional<egress::TrustBundle> &trust) noexcept;

    //-----------------------------------------------------------------
    /// Update client and return path info
    //-----------------------------------------------------------------
    ErrorOr<Path> processPath(
        PATH_PROCESSING_TYPE type, const Path &path,
        std::shared_ptr<Azure::Storage::Blobs::BlobContainerClient>
            &blobContainerClient) noexcept;

    //-----------------------------------------------------------------
    /// Process specific entry object
    //-----------------------------------------------------------------
    Error processEntry(const Azure::Storage::Blobs::Models::BlobItem &blob,
                       Entry &object, const ScanAddObject &addObject) noexcept;
    Error processContainers(const ScanAddObject &addObject) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Parsed configuration
    //-----------------------------------------------------------------
    BlobConfig m_blobConfig;
    BlobClient m_client;
    mutable async::MutexLock m_lock;
    std::unordered_map<Text,
                       Azure::Storage::Blobs::Models::BlobContainerAccessPolicy>
        m_accessPolicies;

    //-----------------------------------------------------------------
    /// @details
    ///		Whether each container is there, by its URL, as blobGone found
    ///		it: asked once per container for the endpoint's life, and only
    ///		when a 404 carried no error code
    //-----------------------------------------------------------------
    std::unordered_map<std::string, bool> m_containerThere;
};

//-------------------------------------------------------------------------
/// @details
///		Define the common class for this filter
//-------------------------------------------------------------------------
class IFilterGlobal : public IServiceFilterGlobal {
public:
    using Config = IServiceConfig;
    using Parent = IServiceFilterGlobal;
    using Parent::Parent;

    //-----------------------------------------------------------------
    ///	@details
    ///		Allow the filter instance to see our private data. We can
    ///		either make it public, or limit the scope to
    ///		IFilterInstance
    //-----------------------------------------------------------------
    friend IFilterInstance;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Level;

    //-----------------------------------------------------------------
    /// @details
    ///		Declare our factory info
    //-----------------------------------------------------------------
    static constexpr auto Factory = Factory::makeFactory<IFilterGlobal, Parent>(Type);
};

//-------------------------------------------------------------------------
/// @details
///		Define the instance class for this filter
//-------------------------------------------------------------------------
class IFilterInstance : public IServiceFilterInstance {
public:
    using Config = IServiceConfig;
    using Parent = IServiceFilterInstance;

    //-----------------------------------------------------------------
    ///	@details
    ///		The trace flag for this component
    //-----------------------------------------------------------------
    static constexpr auto LogLevel = Level;

    //-----------------------------------------------------------------
    // Constructor/destructor
    //-----------------------------------------------------------------
    IFilterInstance(const FactoryArgs &args) noexcept
        : Parent(args),
          endpoint((static_cast<IFilterEndpoint &>(*args.endpoint))),
          global((static_cast<IFilterGlobal &>(*args.global))) {};
    virtual ~IFilterInstance() {};

    //-----------------------------------------------------------------
    /// @details
    ///		Declare our factory info
    //-----------------------------------------------------------------
    static constexpr auto Factory = Factory::makeFactory<IFilterInstance, Parent>(Type);

    //-----------------------------------------------------------------
    // Public API
    //-----------------------------------------------------------------
    virtual Error beginFilterInstance() noexcept override;
    virtual Error renderObject(ServicePipe &target,
                               Entry &object) noexcept override;
    virtual Error removeObject(Entry &object) noexcept override;
    virtual Error checkChanged(Entry &object) noexcept override;
    virtual ErrorOr<bool> stat(Entry &object) noexcept override;

    virtual Error getPermissions(Entry &entry) noexcept override;
    virtual ErrorOr<std::list<Text>> outputPermissions() noexcept override;
    Error mapId(TextView idStr, std::unordered_set<Text> &mappedIds) noexcept;

    bool hasAllRights(const std::string &permission) noexcept {
        if (permission.empty()) return false;

        return permission.find('r') != string::npos &&  // read
               permission.find('w') != string::npos &&  // write
               permission.find('a') != string::npos &&  // add
               permission.find('c') != string::npos &&  // create
               permission.find('d') != string::npos &&  // delete
               permission.find('l') != string::npos;    // list
    }

    ErrorOr<perms::Rights> getRights(
        const std::string &permission) noexcept {
        using namespace rocketride::perms;
        if (permission.empty())
            return APERR(Ec::NoPermissions, "Permissions are not set");

        Rights rights;
        bool hasRead = permission.find('r') != string::npos;
        bool hasWrite = permission.find('w') != string::npos;
        if (hasRead && hasWrite) {
            rights.canRead = true;
            rights.canWrite = true;
        } else if (hasRead) {
            rights.canRead = true;
        } else if (hasWrite) {
            rights.canWrite = true;
        }

        return rights;
    }

    //-----------------------------------------------------------------
    /// @details
    ///		Public functions used for store
    //-----------------------------------------------------------------
    virtual Error open(Entry &entry) noexcept override;
    virtual Error writeTag(const TAG *pTag) noexcept override;
    virtual Error close() noexcept override;

protected:
    //-----------------------------------------------------------------
    /// @details
    ///		Private functions used for store
    //-----------------------------------------------------------------
    Error processObjectStreamData(const TAG_OBJECT_STREAM_DATA *pTag) noexcept;

    //-----------------------------------------------------------------
    // @details
    //      Implementation function used to render the object
    //-----------------------------------------------------------------
    Error sendTagMetadata(ServicePipe &target, Entry &object) noexcept;
    Error renderStandardFile(ServicePipe &target, Entry &object) noexcept;
    Error sendTagBeginStream(ServicePipe &target, TAG *pTagBuffer,
                             Entry &object) noexcept;
    Error sendTagEndStream(ServicePipe &target) noexcept override;

    //
    Error processMetadata(const TAG_OBJECT_METADATA *pTag) noexcept;
    Error setMetadata() noexcept;
    Error isObjectUpdateNeeded() noexcept;

    //-----------------------------------------------------------------
    // @details
    //      Update client and extract path
    //-----------------------------------------------------------------
    ErrorOr<Path> processPath(
        const Entry &object,
        std::shared_ptr<Azure::Storage::Blobs::BlobContainerClient>
            &blobContainerClient) noexcept {
        Path path;
        if (auto ccode = Url::toPath(object.url(), path)) return ccode;
        return endpoint.processPath(PATH_PROCESSING_TYPE::ACCOUNT_AND_CONTAINER,
                                    path, blobContainerClient);
    }

private:
    //-----------------------------------------------------------------
    // Reference to the bound pipe
    //-----------------------------------------------------------------
    IFilterGlobal &global;

    //-----------------------------------------------------------------
    // Reference to the bound pipe
    //-----------------------------------------------------------------
    IFilterEndpoint &endpoint;

    //-----------------------------------------------------------------
    /// @details
    ///     Part data of the current target object to upload.
    //-----------------------------------------------------------------
    memory::Data<Byte> m_targetObjectDataBuffer;
    unsigned int m_offset = 0;
    std::vector<std::string> m_blockIds;
    BlobClient m_client;
    //-----------------------------------------------------------------
    ///	@details
    ///		Size of the single part at multipart upload
    //-----------------------------------------------------------------
    size_t m_azurePartSize = 0;

    //-----------------------------------------------------------------
    ///	@details
    ///		Default size of the single part at multipart upload
    //-----------------------------------------------------------------
    static constexpr auto m_azureDefaultPartSize = 8_mb;

    //-----------------------------------------------------------------
    ///	@details
    ///		Max number of parts at multipart upload
    //-----------------------------------------------------------------
    static constexpr auto m_azureMaxPartNumber = 10000;

    //-----------------------------------------------------------------
    /// @details
    ///     Path to current target object to upload.
    //-----------------------------------------------------------------
    Path m_TargetObjectPath;

    //-----------------------------------------------------------------
    /// @details
    ///     Flag that indicates if metadata should be set at the
    ///     `close` step
    //-----------------------------------------------------------------
    bool m_setMetadata = true;
};

// helper function
time_t convertFromAzureDateTime(const Azure::DateTime &dt) noexcept;
}  // namespace rocketride::store::filter::azure
