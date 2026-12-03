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
// Defines the stat interface for the generic S3/object storage endpoint
//
//-----------------------------------------------------------------------------
#include "base.hpp"

namespace engine::store::filter::baseObjectStore {
//---------------------------------------------------------------------
/// @details
///		Determines existence of the entry
///	@param[in]	entry
///		The entry that should be stat-ed
///	@returns
///		ErrorOr<bool>
///         - where
///             Error if there are some errors
///             true  if file was deleted
///             false if entry exists is a file
//---------------------------------------------------------------------

ErrorOr<bool> IBaseInstance::stat(Entry &entry) noexcept {
    Error ccode;
    // Get the path from URL
    Text path;
    if (ccode = Url::toPath(entry.url(), path)) return ccode;

    LOGT("Checking existence of file:", entry.url().fileName());

    Text bucket, key;
    endpoint.extractBucketAndKeyFromPath(path, bucket, key);

    // Define a HeadObjectRequest
    const auto objectsReq =
        Aws::S3::Model::HeadObjectRequest().WithBucket(bucket).WithKey(key);

    // Get the metadata from the bucket, on a client made again if an error
    // dropped it
    if (ccode = ensureClient()) return ccode;
    auto objectsResp = m_streamClient->HeadObject(objectsReq);
    if (objectsResp.IsSuccess()) return false;

    // Deleted only when the object is gone from a bucket that exists, as
    // the store itself says. Anything else is an error: recorded as a
    // deletion, it would drop an object that is still there
    const auto &error = objectsResp.GetError();
    const auto status = error.GetResponseCode();
    const auto type = error.GetErrorType();

    // Step 1: errors whatever the status: the proxy's refusal (its 404 is
    // one), no response at all, and a missing bucket, which would mark
    // every object in it deleted
    if (refusedByProxy(error) ||
        status == Aws::Http::HttpResponseCode::REQUEST_NOT_MADE ||
        type == Aws::S3::S3Errors::NO_SUCH_BUCKET)
        return errorFromS3Error(m_streamClient, _location, error, bucket);

    // Step 2: anything but a not-found is an error (401, 403, a 5xx ...)
    if (status != Aws::Http::HttpResponseCode::NOT_FOUND &&
        type != Aws::S3::S3Errors::NO_SUCH_KEY &&
        type != Aws::S3::S3Errors::RESOURCE_NOT_FOUND)
        return errorFromS3Error(m_streamClient, _location, error, bucket);

    // Step 3: the store named the key itself (NoSuchKey, from a body)
    if (type == Aws::S3::S3Errors::NO_SUCH_KEY) return true;

    // Step 4: a HeadObject's 404 has no body, so a missing object and a
    // missing bucket answer alike: deleted only in a bucket that exists
    // now. Asked after every such 404 (HeadBucket, which the s3 type's
    // rules allow on a listed bucket), never taken from earlier in the
    // run: a bucket deleted since would mark every object in it deleted.
    // Asked after the HeadObject, so a bucket gone between the two is an
    // error too
    auto bucketResp = m_streamClient->HeadBucket(
        Aws::S3::Model::HeadBucketRequest().WithBucket(bucket));
    if (bucketResp.IsSuccess()) return true;

    const auto &bucketError = bucketResp.GetError();
    if (!refusedByProxy(bucketError) &&
        bucketError.GetResponseCode() == Aws::Http::HttpResponseCode::NOT_FOUND)
        return APERR(Ec::NotFound,
                     _ts("The bucket '", bucket,
                         "' was not found: its objects are not marked "
                         "deleted"));
    return errorFromS3Error(m_streamClient, _location, bucketError, bucket);
}
}  // namespace engine::store::filter::baseObjectStore