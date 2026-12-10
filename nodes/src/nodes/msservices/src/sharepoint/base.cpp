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
//	Declares the object for working with Ms Email.
//
//-----------------------------------------------------------------------------
#include "msservices.hpp"

namespace engine::store::filter::sharepoint {
using namespace utility;

//-------------------------------------------------------------------------
/// @details
///		A percent-encoded path, decoded: each %XX (two hex digits) its byte,
///		so a UTF-8 name comes back whole; a "%" not followed by two hex
///		digits is kept as it is
///	@param[in]	encoded
///		The path as Graph wrote it
//-------------------------------------------------------------------------
static Text percentDecoded(TextView encoded) noexcept {
    const auto hex = [](char chr) -> int {
        if (chr >= '0' && chr <= '9') return chr - '0';
        if (chr >= 'a' && chr <= 'f') return chr - 'a' + 10;
        if (chr >= 'A' && chr <= 'F') return chr - 'A' + 10;
        return -1;
    };
    Text decoded;
    for (size_t at = 0; at < encoded.size(); ++at) {
        if (encoded[at] == '%' && at + 2 < encoded.size() &&
            hex(encoded[at + 1]) >= 0 && hex(encoded[at + 2]) >= 0) {
            decoded += (char)(hex(encoded[at + 1]) * 16 + hex(encoded[at + 2]));
            at += 2;
            continue;
        }
        decoded += encoded[at];
    }
    return decoded;
}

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
///		Destructor - ends the endpoint. We need to do this here since, if
///		we just let the IServiceEndpoint do it, it will only clean up
///		itself, not our allocations
//-------------------------------------------------------------------------
IFilterEndpoint::~IFilterEndpoint() { endEndpoint(); };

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

    // Call the parent first so open mode is set
    if (auto ccode = Parent::beginEndpoint(openMode_)) return ccode;

    // Returns if processing "deleted" resource
    // Prevents connection to the deleted resource which might not be available
    // at all
    bool deleted = config.serviceConfig.lookup<bool>("deleted");
    if (deleted) return {};

    // IN CONNECTION MODE, CONFIG MODE SIGNS IN TO NOTHING. Config mode is
    // what the single-component validate and the form's test open, and the
    // app registration is not in the pipeline there: it is in a connection,
    // which only a RUN resolves. Building a client would therefore fail for
    // a reason that is not the person's - so the structure is validated,
    // validateConfig says the sign-in is checked at a run, and no client is
    // built. Settings mode is untouched and still signs in here, which is
    // what makes a wrong secret a validate error
    if (m_msConfig->m_fromConnection && openMode_ == OPEN_MODE::CONFIG)
        return {};

    // Do not call beginEndpoint/endEndpoint for commitScan
    if (config.jobConfig["type"].asString() != task::commitScan::Task::Type) {
        auto ccode = createClient();
        if (ccode.hasCcode()) return ccode.ccode();

        m_msSharepointNode = ccode.value();
    }
    return {};
}

//-----------------------------------------------------------------
/// @details
///		This function is called as one of the last steps in
///     construction of the endpoint. We will use it to parse
///     the email information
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
    if (auto ccode = SharePointCppConfig::__fromJson(config, m_msConfig))
        return ccode;

    // IN CONNECTION MODE THE FETCH IS NOT MADE HERE. This runs for every way
    // an endpoint is built, the single-component validate among them, and
    // validate signs in to nothing: what it installs is the hook, and the
    // first fetch happens where a CLIENT is built. The hook holds `this`,
    // and the config it writes into is this endpoint's own, so nothing of a
    // connection is shared between endpoints or kept anywhere static
    if (m_msConfig->m_fromConnection)
        m_msConfig->m_refresh = [this]() noexcept { return fetchConnection(); };

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Asks the server for this node's SharePoint connection and puts its
///		app registration on the config
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IFilterEndpoint::fetchConnection() noexcept {
    // THE ENGINE'S OWN CREDENTIAL CALL, the one the azure and objstore nodes
    // already use (egress::credentialFields): it names the asking node from
    // the record the SERVER put in this node's config, so nothing here - and
    // nothing in the node's configuration - says who is asking, and it
    // carries the current binding when there is one
    auto served = egress::credentialFields(config, "sharepoint"_tv);
    if (!served) return served.ccode();

    auto &fields = *served;

    // THE TENANT IS THE NODE'S, AND A CONNECTION FOR ANOTHER ONE IS REFUSED.
    // The node's tenant says which directory this source reads; a connection
    // minted for a different one would read another directory's SharePoint
    // under a pipeline that names this one, which is worth refusing rather
    // than following. Both tenants are named, because a person has to know
    // which of the two to change. An empty tenant on the connection is not a
    // mismatch: the connection simply does not pin one
    Text connectionTenant;
    fields.lookupAssign("tenant", connectionTenant);
    if (connectionTenant && connectionTenant != m_msConfig->m_tenantId)
        return APERR(Ec::NoPermissions,
                     "the SharePoint connection is for tenant",
                     connectionTenant, "and this source reads tenant",
                     m_msConfig->m_tenantId);

    // The app registration, as the connection holds it. Both are required of
    // a connection: one without them cannot sign in, and saying so here
    // names the connection rather than letting Graph answer "unauthorized"
    Text clientId;
    Text clientSecret;
    fields.lookupAssign("clientId", clientId);
    fields.lookupAssign("clientSecret", clientSecret);
    if (!clientId || !clientSecret)
        return APERR(Ec::InvalidParam,
                     "the SharePoint connection has no client id or no client "
                     "secret");

    // Under the config's own lock: this config is shared by every client
    // of this endpoint, and one of them may be signing in with these two
    // Texts as they are written (MsConfig::m_credentialLock says why)
    _block() {
        std::lock_guard guard{m_msConfig->m_credentialLock};
        m_msConfig->m_clientId = _mv(clientId);
        m_msConfig->m_clientSecret = _mv(clientSecret);
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Checks the configuration, and says what a connection-mode source
///		does NOT check here
///	@param[in]	syntaxOnly
///		Only the shape, without the node's own judgements
///	@returns
///		Error, or a warning that reaches the validate result's `warnings`
//-------------------------------------------------------------------------
Error IFilterEndpoint::validateConfig(bool syntaxOnly) noexcept {
    if (auto ccode = Parent::validateConfig(syntaxOnly)) return ccode;

    // In its settings mode the endpoint has already signed in by the time
    // this runs - beginEndpoint builds a client in config mode too - so a
    // wrong secret is a validate error, as it has always been. In connection
    // mode nothing was signed in to, and a person reading the form should be
    // told that rather than left to assume a test happened
    if (!m_msConfig->m_fromConnection) return {};

    return APERR(Ec::Warning,
                 "This source takes its app registration from a SharePoint "
                 "connection, so nothing is signed in to while the form is "
                 "open: the connection's own sign-in is checked when the "
                 "pipeline runs");
}

//-------------------------------------------------------------------------
/// @details
///		end the endpoint operation
//-------------------------------------------------------------------------
Error IFilterEndpoint::endEndpoint() noexcept {
    // And call the parent FIRST: it waits for the calls already in flight,
    // and one of them may be signing in with what the connection served. A
    // clear before that wait would hand a running sign-in an empty client id
    // and secret, and the parent's wait can time out with the endpoint still
    // alive, so the clear has to be after it rather than before
    auto ccode = Parent::endEndpoint();

    // WHAT THE CONNECTION SERVED GOES WHEN THE ENDPOINT DOES. The values
    // belong to the caller this endpoint was serving, so they are dropped
    // rather than left on a config that other references may still hold, and
    // the hook goes with them: it holds `this`, and an endpoint that has
    // ended must not be asked to fetch anything again. The node's own
    // settings are left alone - they are the pipeline's, not a connection's
    // - and the expiry is pushed into the past so nothing can sign in with
    // what is no longer there.
    //
    // NOT WHEN THE ENDPOINT IS LEFT WHOLE, though. Ec::Timeout from the
    // parent means a call is still in flight and the endpoint stays alive
    // for it (IServiceEndpoint::endEndpointRetrying, which asks again up to
    // its retry count); clearing then would hand that running call an empty
    // client id and secret, and drop a hook it may be inside. The retry that
    // succeeds clears instead, and an end that never succeeds goes with the
    // process. Any OTHER failure did end the endpoint, so the values go.
    //
    // Under the config's lock, like every other write of these two
    const bool leftWhole = ccode && ccode.code() == Ec::Timeout;
    if (!leftWhole && m_msConfig->m_fromConnection) {
        std::lock_guard guard{m_msConfig->m_credentialLock};
        m_msConfig->m_refresh = {};
        m_msConfig->m_clientId.clear();
        m_msConfig->m_clientSecret.clear();
        m_msConfig->m_expires_at = std::time(0);
    }

    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		end the endpoint operation
//-------------------------------------------------------------------------
ErrorOr<std::shared_ptr<MsSharepointNode>>
IFilterEndpoint::createClient() noexcept {
    // Start the endpoint
    std::shared_ptr<MsSharepointNode> msSharepointNode(
        new MsSharepointNode(m_msConfig));

    // Parse it and get the keys, bucket, etc
    auto ccode = msSharepointNode->createConnection();
    if (ccode) return ccode;
    return msSharepointNode;
}

//-----------------------------------------------------------------
/// @details
///		Make static, finalized configs
//-----------------------------------------------------------------
Error IFilterEndpoint::getConfigSubKey(Text &key) noexcept {
    if (config.serviceMode == SERVICE_MODE::SOURCE) {
        key = _ts(m_msConfig->m_tenantId);
    } else {
        key = _ts(m_msConfig->m_tenantId, "/", config.storePath);
    }
    return {};
}

//-----------------------------------------------------------------
/// @details
///		Get targetsiteId, if not present then get siteid
//-----------------------------------------------------------------
ErrorOr<Text> IFilterEndpoint::getTargetSiteId(const Text &siteName) noexcept {
    if (targetSiteId.empty()) {
        auto ccode = m_msSharepointNode->getSiteId(siteName);
        if (ccode.hasCcode()) return ccode.ccode();
        targetSiteId = ccode.value();
    }
    return targetSiteId;
}
//-------------------------------------------------------------------------
/// @details
///		create client for connection to sharepoint
//-------------------------------------------------------------------------
Error IFilterInstance::getClient() noexcept {
    // Start the endpoint
    // Parse it and get the keys, bucket, etc
    auto ccode = endpoint.createClient();
    if (ccode.hasCcode()) return ccode.ccode();

    m_msSharepointNode = ccode.value();

    return {};
}

//-------------------------------------------------------------------------
/// @details
///     Render object
/// @param[in]  target
///     the output channel
/// @param[in]  object
///     object information
/// @returns
///     Error
//-------------------------------------------------------------------------
Error IFilterInstance::renderObject(ServicePipe &target,
                                    Entry &object) noexcept {
    Error ccode;

    LOGT("Rendering Sharepoint object {}", object);

    // create new connection
    if (auto ccode = getClient()) {
        object.completionCode(ccode);
        return {};
    }

    do {
        // Output the begin tag
        if ((ccode = sendTagBeginObject(target))) break;

        // body
        if ((ccode = renderStandardFile(target, object))) break;

        // Output the end tag
        ccode = sendTagEndObject(target, ccode);

    } while (false);

    // Now, if it was the object that failed, then return the no
    // error since it was not the target, and we can continue
    return (ccode && object.objectFailed()) ? Error() : ccode;
}

//-------------------------------------------------------------------------
/// @details
///        Store a standard file
///    @param[in]    target
///        The target endpoint to which to send data
///    @param[in]    object
///        The filled in object from the job runner
///    @returns
///        Error
//-------------------------------------------------------------------------
Error IFilterInstance::renderStandardFile(ServicePipe &target,
                                          Entry &object) noexcept {
    LOGT("Rendering Sharepoint object {}", object.fileName());
    Error ccode;
    auto start = time::now();

    // Get the internal tag buffer
    TAG *pTagBuffer;
    if (ccode = getTagBuffer(&pTagBuffer)) return ccode;

    LOGT("Rendering metadata for", object.fileName());

    // Store file metadata
    if (ccode = sendTagMetadata(target, object)) {
        object.completionCode(ccode);
        return {};
    }

    LOGT("Rendering begin stream for Sharepoint object {}", object.fileName());
    if (ccode = sendTagBeginStream(target, m_pTagBuffer, object)) {
        return ccode;
    }

    auto size = object.size();
    m_msSharepointNode->clearSizes();
    m_msSharepointNode->setTotalSize(size);

    auto downloadCcode = m_msSharepointNode->getDownloadUrl(object);
    if (downloadCcode.hasCcode()) {
        object.completionCode(downloadCcode.ccode());
        return {};
    }
    Text downloadUrl = downloadCcode.value();

    while (size) {
        // Read the data
        auto data = m_msSharepointNode->downloadInChunksFile(downloadUrl);
        if (data.hasCcode()) {
            object.completionCode(data.ccode());
            return {};
        }

        if (!data.hasValue()) {
            object.completionCode(APERR(Ec::NotFound, "Item not found"));
            return {};
        }
        auto &dataVec = data.value();
        auto const dataVa = dataVec.size();

        size_t dataSize = dataVa;
        size_t offset = 0;
        while (dataSize) {
            auto sizeToRead = dataSize > MAX_IOSIZE ? MAX_IOSIZE : dataSize;
            // Build the tag
            const auto pDataTag = TAG_OBJECT_STREAM_DATA::build(m_pTagBuffer);
            auto dataBuffer = OutputData(pDataTag->data.data, sizeToRead);
            unsigned char *ptr = dataBuffer.template cast<unsigned char>();
            std::copy(dataVec.begin() + offset,
                      dataVec.begin() + offset + sizeToRead, ptr);

            // Indicate end of TAG buffer
            pDataTag->setDataSize(_cast<Dword>(sizeToRead));

            // Write the data stream
            if (ccode = pDown->sendTag(target, pDataTag)) return ccode;

            dataSize -= sizeToRead;
            offset += sizeToRead;
        }
        size -= dataVa;
    }

    LOGT("Rendering elapsed {}, completed {} object", time::now() - start,
         object.name.get());

    ccode = sendTagEndStream(target);

    // Now, if it was the object that failed, then return the no error since
    // it was not the target, and we can continue
    if (ccode && object.objectFailed()) return {};

    // End the stream
    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///        Starts rendering the metadata
///    @param[in]    target
///        The Pipe to render the object to
///    @param[in]    object
///        The entry object
///    @returns
///        Error
//-------------------------------------------------------------------------
Error IFilterInstance::sendTagMetadata(ServicePipe &target,
                                       Entry &object) noexcept {
    Error ccode;

    // Get the internal tag buffer
    TAG *pTagBuffer;
    if (ccode = getTagBuffer(&pTagBuffer)) return ccode;

    // Get the path
    Text path;
    if (ccode = Url::toPath(object.url(), path)) return ccode;

    json::Value data;
    // Unset Windows flag
    data["flags"] = TAG_OBJECT_METADATA::FLAGS::NONE;
    data["path"] = path;
    data["url"] = (TextView)object.url.get().fullpath().gen();
    data["isContainer"] = false;
    data["isLink"] = false;
    data["size"] = object.size.get();
#ifdef ROCKETRIDE_PLAT_MAC
    data["accessTime"] = static_cast<unsigned long>(object.accessTime());
    data["modifyTime"] = static_cast<unsigned long>(object.modifyTime());
#else
    data["accessTime"] = object.accessTime();
    data["modifyTime"] = object.modifyTime();
#endif
    data["objstore"] = object.metadata.get().stringify(true);

    // Stringify the json object
    auto metadataString = data.stringify(true);

    // Build the tag
    const auto pMetadata =
        TAG_OBJECT_METADATA::build(pTagBuffer, &metadataString)
            ->setAttributes(TAG_ATTRIBUTES::INSTANCE_DATA);

    // Write it out
    return pDown->sendTag(target, pMetadata);
}

//-------------------------------------------------------------------------
/// @details
///        Starts rendering the file data
///    @param[in]    target
///        The Pipe to render the object to
///    @param[in]    pTagBuffer
///        The tag buffer used for a new tag
///    @param[in]    object
///        The object
///    @returns
///        Error
//-------------------------------------------------------------------------
Error IFilterInstance::sendTagBeginStream(ServicePipe &target, TAG *pTagBuffer,
                                          Entry &object) noexcept {
    // Setup
    auto type = TAG_OBJECT_STREAM_BEGIN::STREAM_TYPE::STREAM_DATA;
    size_t streamOffset = 0;

    // Setup the default stream begin tag
    auto pStreamBeginTag = TAG_OBJECT_STREAM_BEGIN::build(pTagBuffer, type);

    pStreamBeginTag->setStreamOffset(streamOffset);

    // Write it
    if (auto ccode = pDown->sendTag(target, pStreamBeginTag)) return ccode;

    return {};
}

//-------------------------------------------------------------------------
/// @details
///        Ends rendering the file data
///    @param[in]    target
///        The Pipe to render the object to
///    @returns
///        Error
//-------------------------------------------------------------------------
Error IFilterInstance::sendTagEndStream(ServicePipe &target) noexcept {
    // Create the tag
    const auto streamEndTag = TAG_OBJECT_STREAM_END();

    // Write the stream end tag
    return pDown->sendTag(target, &streamEndTag);
};

//-------------------------------------------------------------------------
/// @details
///		Checks if an object has been deleted
///	@param[inout] object
///		The entry to update
///	@returns
///		Error
//-------------------------------------------------------------------------
ErrorOr<bool> IFilterInstance::stat(Entry &object) noexcept {
    // The object's unique URL names its site and drive by id; one with no
    // unique URL (a scan sets it only for a sync endpoint, which SharePoint's
    // services file does not declare) or one naming fewer cannot be looked
    // up: it fails, never "deleted". Url::path() throws on an unset URL and
    // Path::at past its end is undefined, both inside this noexcept
    const auto noUniqueUrl = [&object] {
        object.completionCode(APERR(Ec::InvalidFormat,
                                    "The SharePoint object has no unique URL "
                                    "naming its site and drive:",
                                    object.name()));
        return false;
    };
    if (!object.uniqueUrl) return noUniqueUrl();
    auto fullPath = object.uniqueUrl().path();
    if (fullPath.count() <= DRIVE_POS) return noUniqueUrl();
    Text siteId = fullPath.at(0);
    Text driveId = fullPath.at(DRIVE_POS);

    // The object's path is site/drive/folders/name as the scan named it. One
    // whose path names no drive cannot be placed: it fails before any lookup,
    // so it fails whatever Graph answers (it was "deleted" on a 404 and
    // failed on a 200 before), never "deleted"
    const auto &urlPath = object.url().path();
    if (urlPath.count() <= DRIVE_POS) {
        object.completionCode(APERR(Ec::InvalidFormat,
                                    "The SharePoint object's path names no "
                                    "drive:",
                                    object.path()));
        return false;
    }

    // No client, or a lookup that failed (a request refused, or its retries
    // spent), says nothing of the item: this object fails and the task goes
    // on with the next. Never "deleted", which would mark every object so
    // when SharePoint cannot be reached
    if (auto ccode = getClient()) {
        object.completionCode(ccode);
        return false;
    }

    auto pathDetails =
        m_msSharepointNode->getItemPath(siteId, driveId, object.uniqueName());
    if (pathDetails.hasCcode() && !(pathDetails.ccode() == Ec::NotFound)) {
        object.completionCode(pathDetails.ccode());
        return false;
    }
    // Graph's answer that the item is not there: deleted
    if (pathDetails.hasCcode() || !pathDetails.hasValue()) return true;

    // Where Graph has the item: the object's site and drive (its unique URL
    // named the drive the lookup went to), the folder path in the drive
    // ("" at the drive's root), its name. The drive was missing here before,
    // so no item ever matched and every one read as moved, i.e. deleted
    Text objectPath;
    for (size_t at = 0; at < urlPath.count(); ++at)
        objectPath += at ? _ts("/", urlPath.at(at)) : Text{urlPath.at(at)};
    // Graph's parentReference.path is percent-encoded ("/drive/root:/
    // Documents/my%20file.docx"); the scan named the folders by their own
    // names, so the path is decoded before the two are compared
    Text actualPath =
        _ts(urlPath.at(0), "/", urlPath.at(DRIVE_POS),
            percentDecoded(pathDetails.value()), "/", object.name());

    // return false in case of match
    return !(0 == Utf8icmp(objectPath, actualPath));
}

}  // namespace engine::store::filter::sharepoint