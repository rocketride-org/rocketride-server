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
//	Defines the stat function.
//  These are for object existence//
//-----------------------------------------------------------------------------

#include "azure.hpp"

namespace rocketride::store::filter::azure {
//---------------------------------------------------------------------
/// @details
///		Determines existence of the entry
///	@param[in]	object
///		The entry object that should be stat-ed
///	@returns
///		ErrorOr<bool>
///         - where
///             Error if there are some errors
///             true  if the blob is gone: the storage account's own 404
///             for the blob, its container there (blobGone), and nothing
///             else; false if it exists. A missing container, a refusal
///             (the proxy's, or a 401 or 403), any other status and a
///             transport failure are errors, never a deletion
//---------------------------------------------------------------------
ErrorOr<bool> IFilterInstance::stat(Entry &object) noexcept {
    LOGT("Checking existence of Azure object '{}'", object.fileName());
    std::shared_ptr<Azure::Storage::Blobs::BlobContainerClient>
        blobContainerClient;
    auto errorOr = processPath(object, blobContainerClient);
    if (errorOr.hasCcode()) return errorOr.ccode();
    Text pathName = errorOr.value().gen();

    LOGT("Checking for changes Azure object '{}'", pathName);
    try {
        auto blob = blobContainerClient->GetBlobClient(pathName);
        auto blobValues = blob.GetProperties().Value;

        // Not in Hot Storage: it exists, and is skipped when rendered
        auto accessTier = blobValues.AccessTier.ValueOr(
            Azure::Storage::Blobs::Models::AccessTier::Cold);
        if (accessTier != Azure::Storage::Blobs::Models::AccessTier::Hot)
            MONERR(warning, Ec::Warning,
                   "Skipping: Blob has been moved out of the hot storage",
                   pathName);
        return false;
    } catch (const Azure::Core::RequestFailedException &failure) {
        if (endpoint.blobGone(failure, *blobContainerClient)) {
            MONERR(warning, Ec::Warning,
                   "Azure blob check for existance: blob '", pathName,
                   "' doesn't exist");
            return true;
        }
        return requestError(_location, "Checking the Azure blob", failure);
    } catch (const std::exception &e) {
        return APERRLL(Error, Ec::Exception, _location,
                       "Checking the Azure blob", e);
    } catch (...) {
        // This function is noexcept: an exception that is not a
        // std::exception fails the call rather than the engine
        return APERRLL(Error, Ec::Exception, _location,
                       "Checking the Azure blob",
                       ": the Azure SDK failed in a way it does not "
                       "describe");
    }
}

}  // namespace rocketride::store::filter::azure
