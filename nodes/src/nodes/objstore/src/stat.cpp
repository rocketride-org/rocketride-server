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
///             true  if file was deleted: the store named the key
///                   missing (NoSuchKey), and nothing else
///             false if entry exists is a file
///	@notes
///		The node is S3 only: its two services (aws:// and objstore://)
///		reach the store through the s3 connection type, Amazon S3 or an
///		S3-compatible store (MinIO, a GCS bucket through its
///		S3-interoperable XML API ...), each of which names a missing key
///		NoSuchKey and a missing bucket NoSuchBucket in its XML error's
///		<Code>. Azure Blob is the azure node's own stat (its blobGone
///		reads x-ms-error-code); GCS through its JSON API is the gcs
///		connection's, which this node never takes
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

    // Step 4: a HeadObject's 404 has no body (a HEAD's answer never has
    // one), so on Amazon S3 a missing object and a missing bucket answer
    // alike. The same key is asked again with a GET, whose error has a
    // body that says which is missing, read by the SDK into the error's
    // type. A bucket's HeadBucket would say nothing about the key: a
    // bucket gone at the HeadObject and made again before it answers 200
    // for an object that was never checked (R335). Only the first byte
    // is asked for, so an object that is there is not downloaded. The s3
    // type's rules allow any method on an object of a listed bucket
    // (^/($scopes)/.), and the proxy relays Range as sent. Asked after
    // every such 404, never taken from earlier in the run
    auto getResp = m_streamClient->GetObject(Aws::S3::Model::GetObjectRequest()
                                                 .WithBucket(bucket)
                                                 .WithKey(key)
                                                 .WithRange("bytes=0-0"));

    // There (200, or the 206 of its first byte): not deleted. It answered
    // the HeadObject 404 a moment ago, so it was written between the two
    // calls (or the store's listing and reads disagreed for a moment):
    // the GET is the later answer, and the object is there now
    if (getResp.IsSuccess()) return false;

    const auto &getError = getResp.GetError();
    const auto getStatus = getError.GetResponseCode();
    const auto getType = getError.GetErrorType();

    // The proxy's refusal is never the store's answer: an error
    if (refusedByProxy(getError))
        return errorFromS3Error(m_streamClient, _location, getError, bucket);

    // 416 (InvalidRange): an empty object, which has no first byte, so it
    // is there. bytes=0-0 is satisfiable for any object of a byte or more
    if (getStatus ==
        Aws::Http::HttpResponseCode::REQUESTED_RANGE_NOT_SATISFIABLE)
        return false;

    // The store named the key missing, in a bucket it found: deleted
    if (getType == Aws::S3::S3Errors::NO_SUCH_KEY) return true;

    // The bucket is gone: an error, never every object in it deleted
    if (getType == Aws::S3::S3Errors::NO_SUCH_BUCKET)
        return APERR(Ec::NotFound,
                     _ts("The bucket '", bucket,
                         "' was not found: its objects are not marked "
                         "deleted"));

    // Anything else (a 404 with no code, 401, 403, a 5xx, no response):
    // the key is not known to be missing, so an error. A GET's 404 with no
    // <Code> is not the store's answer: Amazon S3, MinIO, Ceph RGW,
    // Cloudflare R2 and GCS's XML API each name a missing key NoSuchKey in
    // the body of a GET's 404. One without it comes from something in front
    // of the store (a CDN's error page, a reverse proxy's), which may 404
    // for reasons of its own, so a HeadBucket that finds the bucket would
    // not make it a deletion (and a deletion drops the object downstream)
    return errorFromS3Error(m_streamClient, _location, getError, bucket);
}
}  // namespace engine::store::filter::baseObjectStore